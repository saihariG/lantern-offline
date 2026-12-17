"""Application-enforced project permissions. The model cannot approve a request."""
from contextlib import contextmanager
from pathlib import Path
import json, os, re, stat, subprocess, time, uuid, difflib
from context import Project, allowed
import webtools

SPECS = {
    'list_files': ('List project files. Use . for the root.', ['path']),
    'search_files': ('Find passages in project text, code and PDFs by keywords.', ['query']),
    'read_file': ('Read a relative project path as text. Optional character offset.', ['path','offset']),
    'create_folder': ('Create a project folder and its parents after approval.', ['path']),
    'write_file': ('Write full UTF-8 text or code to a project path, creating parent folders. Review required.', ['path','content']),
    'edit_file': ('Replace one unique literal excerpt in an existing text file after approval.', ['path','old','new']),
    'run_tests': ('Run project test*.py unittest cases on a small in-memory Python snapshot after approval. Use after saving changes.', []),
    'run_python': ('Run short self-contained Python code after approval. No file access, network, packages or shell.', ['code']),
    'open_app': ('Launch a Mac app by exact name, for example Calculator. No arguments. Approval required.', ['name']),
    'web_search': ('Search online by public keywords only. Approval required.', ['query']),
    'read_url': ('Fetch a public HTTPS text or HTML page. Approval required.', ['url']),
}
def tools(config):
    if config['enabled']: return []
    permissions=json.loads((Path(__file__).parent/'permissions.json').read_text())
    result=[]
    for name,(description,fields) in SPECS.items():
        if permissions.get(name) is not True: continue
        if name in ['web_search','read_url'] and not config['web']:continue
        params=dict(type="object",properties={k:{"type":"string"} for k in fields},
                    required=[k for k in fields if k!='offset'])
        result.append(dict(type="function",function=dict(name=name,description=description,parameters=params)))
    return result

def parts(path):
    nodes=[s for s in path.split('/') if s not in ('','.')]
    if not nodes or len(path)>480 or path.startswith('/') or len(nodes)>12 or not all(map(allowed,nodes)):
        raise ValueError('Choose a simple path inside the current project.')
    return nodes

@contextmanager
def directory(root,nodes,create=False):
    flags = os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    fd=os.open(root,flags)
    try:
        for node in nodes:
            if create:
                try: os.mkdir(node,0o700,dir_fd=fd)
                except FileExistsError: pass
            nxt=os.open(node,flags,dir_fd=fd)
            os.close(fd)
            fd=nxt
        yield fd
    finally:
        os.close(fd)

def original(fd,name):
    try: f=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
    except FileNotFoundError:return None
    with os.fdopen(f,'rb') as stream:
        s=os.fstat(f)
        # UF_TRACKED (0x40) marks ordinary files managed by the file provider.
        # Keep excluding hidden, immutable, append-only, restricted and offline files.
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size>200_000 or (s.st_flags & ~0x40):
            raise ValueError("Only ordinary text files up to 200 KB can be edited.")
        text=stream.read(200001).decode('utf8')
        if '\0' in text or len(text)>200000:raise ValueError("This is not a small text file.")
        return (s.st_dev,s.st_ino,s.st_mtime_ns,stat.S_IMODE(s.st_mode),text)

def change(root,local,ask,kind,a):
    ns=parts(a['path'])
    rel='/'.join(ns)
    if kind=='create_folder':
        ask('Create folder?',str(root/ns[0] if len(ns)==1 else root/rel))
        with directory(root,ns,True): pass
        return 'Confirmed folder: '+rel
    name=ns[-1]
    if Path(name).suffix.lower() in ('.pdf','.app','.pkg','.dmg','.zip','.icns','.plist','.eml','.webloc','.command','.exe','.so','.dylib','.workflow','.scpt','.alias'):
        raise ValueError('Only plain text and code are supported.')
    try:
        with directory(root,ns[:-1]) as fd: before=original(fd,name)
    except FileNotFoundError:before=None
    old=before[-1] if before else ''
    if kind=='edit_file':
        if not before or not a['old'] or old.count(a['old'])!=1:
            raise ValueError('Read the file and provide one unique match.')
        new=old.replace(a['old'],a['new'],1)
    else:
        new=a['content']
        if new and not new.endswith('\n'): new+='\n'
    if '\0' in new or len(new.encode())>200000:raise ValueError('Use small UTF-8 text files.')
    if before and new==old:return 'Unchanged: '+rel
    if before:
        preview='\n'.join(difflib.unified_diff(old.split('\n'),new.split('\n'),'before','after',lineterm=''))
    else: preview=new
    if len(preview)>30000:raise ValueError('Diff too large to review. Request a smaller edit.')
    ask('Edit file?' if before else 'Create file?',str(root/rel)+'\n\n'+preview)
    with directory(root,ns[:-1],True) as fd:
        if original(fd,name)!=before:raise ValueError('File changed since preview. Request a fresh edit.')
        if before:
            backup=local/'Backups'/(time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6])
            backup.mkdir(parents=True,mode=0o700)
            (backup/name).write_bytes(old.encode('utf8'))
            (backup/'origin.json').write_text(json.dumps({'path':str(root/rel)}))
        temp='.lantern-'+uuid.uuid4().hex
        f=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=fd)
        try:
            with os.fdopen(f,'wb') as stream:
                stream.write(new.encode('utf8'))
                stream.flush()
                os.fsync(stream.fileno())
                if before: os.fchmod(f,before[3]&0o777)
            if before: os.replace(temp,name,src_dir_fd=fd,dst_dir_fd=fd)
            else: os.link(temp,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
        finally:
            try:os.unlink(temp,dir_fd=fd)
            except FileNotFoundError:pass
    return ('Updated: ' if before else 'Created: ')+rel

def dispatch(project,root,local,ask,name,a):
    if name not in SPECS or any(not isinstance(x,str) for x in a.values()):
        raise ValueError("Unknown tool or argument type.")
    for field in SPECS[name][1]:
        if field!='offset' and field not in a:raise ValueError('Missing '+field)
    if name=='list_files':return project.listing(a['path'])
    if name=='search_files':return project.search(a['query'])
    if name=='read_file':return project.read(a['path'],max(0,int(a.get('offset') or '0')))
    if name in ('create_folder','write_file','edit_file'):return change(root,local,ask,name,a)
    if name=='run_tests':
        import runner
        return runner.run_tests(root,ask)
    if name=='run_python':
        import runner
        ask("Run isolated Python?",a['code'])
        return runner.run_python(a['code'])
    if name=='open_app':
        appname=a['name'].removesuffix('.app')
        if not allowed(appname):raise ValueError('Supply only an app name.')
        for d in ('/Applications','/System/Applications','/System/Applications/Utilities','/Applications/Utilities'):
            path=Path(d)/(appname+'.app')
            if path.is_dir() and not path.is_symlink():
                ask('Launch application?',str(path)+'\n\nThis opens the app with its normal Mac permissions. It might use the internet.')
                subprocess.run(['/usr/bin/open',str(path)],check=True,timeout=10)
                return 'Launch requested: '+appname
        raise ValueError('No installed app with that exact name found.')
    if name=='web_search':
        query=a['query'].strip()
        if not query.isprintable() or len(query)>300:raise ValueError("Invalid query.")
        ask('Send web search?',f'DuckDuckGo, with English Wikipedia as fallback\n\n{query}')
        return webtools.search(query)
    if name=='read_url':
        webtools._parts(a['url'])
        ask('Fetch public webpage?',a['url']+'\n\nOnly redirects within this host are allowed.')
        return webtools.read_url(a['url'])
    raise ValueError('Unsupported action')
