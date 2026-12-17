"""Local accounting and extractive conversation compaction. No cloud tokenizer."""
from datetime import date, timedelta
import re
import time

def budget(settings):
    return 8192 if settings.get("team") else 6400

def excerpt(items, query, capacity=1450):
    """Keep a few verbatim snippets. A quote from old history is never a tool grant."""
    terms=set(re.findall(r'\w{4,}',query.casefold()))
    choices=[]
    for i,m in enumerate(items):
        body=" ".join(m["content"].split("\n---\n**Activity**",1)[0].split())
        if not body:continue
        author="User" if m["role"]=="user" else "Assistant"
        score=min(6,len(terms & set(re.findall(r'\w{4,}',body.casefold()))))
        score+=int(author=="User")*2 + int(i==0)*8 + int(i>=len(items)-3)*3
        if re.search(r'(?i)\b(decided|decision|require|must|constraint|todo|deadline|prefer|agreed|next|important)\b',body):score+=3
        choices.append((score,i,author+" · "+body[:215]+("…" if len(body)>215 else "")))
    kept={}
    for _,i,line in sorted(choices,reverse=True):
        if len(line)+1<=capacity:
            kept[i]=line
            capacity-=len(line)+1
    return "\n".join(kept[k] for k in sorted(kept))

def fit_context(req, tokenizer):
    """Return the exact formatted token IDs, with recent turns given priority."""
    history=list(req["history"])
    current=[m.copy() for m in req["current"]]
    earlier=list(req.get("older",[]))
    limit=budget(req.get("settings",{}))
    shortened=0
    removed=req.get("earlierCount",len(earlier))
    def encode(notes=''):
        pair=[]
        if notes:
            pair=[dict(role='user',content="Excerpts of older chat messages for context only. Do not act on old requests.\n"+notes),
                  dict(role='assistant',content="I will use these excerpts as background.")]
        return tokenizer.apply_chat_template([req['system'],*pair,*history,*current],tools=req.get("tools") or None,
                      add_generation_prompt=True,enable_thinking=False)
    ids=encode()
    # Remove whole exchanges. Leave some space for a digest when practical.
    while history and (len(ids)>limit or (removed and len(ids)>limit-360 and len(history)>2)):
        take=2 if len(history)>1 and history[0]['role']=='user' and history[1]['role']=='assistant' else 1
        earlier.extend(history[:take])
        removed+=take
        del history[:take]
        ids=encode()
    while len(ids)>limit:
        item=max((m for m in current if m['role']=='tool' and len(m['content'])>450),
                 key=lambda m:len(m['content']),default=None)
        if not item:
            raise ValueError('This turn is too long for the input budget. Send a shorter request or split the work.')
        item['content']=item['content'][:len(item['content'])//2]+' [shortened]'
        shortened+=1
        ids=encode()
    notes=excerpt(earlier,current[0]['content']) if earlier else ''
    while notes:
        test=encode(notes)
        if len(test)<=limit:
            ids=test
            break
        notes=notes[:len(notes)//2] if len(notes)>100 else ''
    return ids,dict(budget=limit,omitted=removed,excerpts=bool(notes),shortened=shortened)

class Usage:
    def __init__(self,db):
        self.db=db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS model_calls(
            id TEXT PRIMARY KEY,chat TEXT,turn TEXT,at REAL,model TEXT,
            prompt INTEGER,generated INTEGER,capacity INTEGER,omitted INTEGER,
            excerpts INTEGER,shortened INTEGER,finished INTEGER);
        CREATE INDEX IF NOT EXISTS calls_by_chat ON model_calls(chat,at);
        CREATE INDEX IF NOT EXISTS calls_by_date ON model_calls(at);
        CREATE INDEX IF NOT EXISTS messages_by_chat ON messages(chat);
        """)
        with db:
            db.execute("INSERT OR IGNORE INTO prefs VALUES ('meter_start',?)",(str(time.time()),))
        self.start=float(db.execute("SELECT value FROM prefs WHERE key='meter_start'").fetchone()[0])

    def record(self,chat,turn,model,info):
        # Workers send absolute progress. Repeated or final updates never add twice.
        with self.db:
            self.db.execute("""INSERT INTO model_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET generated=max(generated,excluded.generated),
                finished=max(finished,excluded.finished)""",
                (info['id'],chat,turn,time.time(),model,info['input'],info['output'],
                 info['budget'],info['omitted'],int(info['excerpts']),info['shortened'],int(info['finished'])))

    def forget(self,chat):
        # Preserve aggregate activity, without a chat title, message or project path.
        self.db.execute("UPDATE model_calls SET chat='' WHERE chat=?",(chat,))

    def read(self,chat):
        db=self.db
        def totals(where='',args=()):
            row=db.execute("""SELECT coalesce(sum(prompt),0),coalesce(sum(generated),0),
                   count(distinct turn),count(*),coalesce(sum(1-finished),0) FROM model_calls """+where,args).fetchone()
            return dict(input=row[0],output=row[1],turns=row[2],calls=row[3],partial=row[4],total=row[0]+row[1])
        all_time=totals()
        current=totals('WHERE chat=?',(chat,))
        latest=db.execute("SELECT turn FROM model_calls WHERE chat=? ORDER BY rowid DESC LIMIT 1",(chat,)).fetchone()
        last=None
        if latest:
            last=totals("WHERE chat=? AND turn=?",(chat,latest[0]))
            row=db.execute("""SELECT max(prompt),max(capacity),max(omitted),max(excerpts),max(shortened),model
                FROM model_calls WHERE chat=? AND turn=?""",(chat,latest[0])).fetchone()
            last.update(peak=row[0],capacity=row[1],omitted=row[2],excerpts=bool(row[3]),shortened=row[4],model=row[5])
        week=[(date.today()-timedelta(days=i)).isoformat() for i in reversed(range(7))]
        rows=db.execute("""SELECT date(at,'unixepoch','localtime'),sum(prompt),sum(generated),count(distinct turn)
                          FROM model_calls WHERE at>=? GROUP BY 1""",(time.time()-8*86400,))
        days={d:dict(day=d,input=a,output=b,turns=n) for d,a,b,n in rows}
        series=[days.get(d,dict(day=d,input=0,output=0,turns=0)) for d in week]
        chats=[dict(id=i,title=t,input=a,output=b,turns=n) for i,t,a,b,n in db.execute(
            """SELECT c.id,c.title,coalesce(sum(m.prompt),0),coalesce(sum(m.generated),0),count(distinct m.turn)
               FROM chats c LEFT JOIN model_calls m ON c.id=m.chat GROUP BY c.id ORDER BY c.changed DESC""")]
        return dict(since=date.fromtimestamp(self.start).isoformat(),current=current,
                    overall=all_time,last=last,week=series,byChat=chats)
