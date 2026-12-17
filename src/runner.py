"""Execute one explicitly approved UTF-8 script. No fallback outside the sandbox."""
import ctypes
import os
from pathlib import Path
import select
import subprocess
import sys
import time


_PROFILE = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-exec
    (require-all (literal (param "BIN")) (process-attribute is-platform-binary)))
(allow file-read* file-map-executable
    (literal (param "BIN"))
    (subpath (param "LIB"))
    (subpath "/usr/lib")
    (subpath "/System/Library/Frameworks")
    (subpath "/System/Library/PrivateFrameworks"))
(deny syscall-unix (syscall-number SYS_socket SYS_socketpair))
"""

# Only Apple's sandbox-exec may start the interpreter. The new interpreter
# checks two expected denials and installs hard limits before receiving code.
_BOOT = """
def _launch():
    import os, resource as r, socket, sys
    for key, limit in ((r.RLIMIT_CORE, 0), (r.RLIMIT_FSIZE, 0), (r.RLIMIT_CPU, 2),
                       (r.RLIMIT_NOFILE, 16), (r.RLIMIT_NPROC, 1)):
        r.setrlimit(key, (limit, limit))
    for probe in (socket.socket, lambda: os.stat('/bin/sh')):
        try:
            probe()
        except PermissionError:
            continue
        sys.exit(73)
    print('LANTERN-ISOLATED', flush=True)
    code = sys.stdin.buffer.read().decode('utf-8')
    sys.argv = ['approved.py']
    scope = vars(sys.modules['__main__'])
    scope['__file__'] = 'approved.py'
    del scope['_launch']
    exec(compile(code, 'approved.py', 'exec'), scope)
_launch()
"""
_READY = b"LANTERN-ISOLATED\n"
_REFUSED = "Python run refused. The macOS sandbox or resource monitor is unavailable."
_MAX_OUTPUT = 12 * 1024


def _monitor(child, source, pidinfo):
    deadline = time.monotonic() + 4
    output = bytearray()
    ready = eof = False
    os.set_blocking(child.stdin.fileno(), False)
    # Darwin PROC_PIDTASKINFO. RSS is sampled, not a hard memory allocation cap.
    info = (ctypes.c_uint64 * 12)()
    while True:
        status = child.poll()
        if status is not None and eof:
            if not ready:
                return _REFUSED
            reason = f"Exit {status}" if status >= 0 else f"Stopped by signal {-status} (CPU limit or crash)"
            return (reason + "\n" + output.decode("utf-8", errors="replace")).rstrip()
        if time.monotonic() > deadline:
            return "Stopped. Four-second time limit exceeded." if ready else _REFUSED
        if status is None:
            if pidinfo(child.pid, 4, 0, info, 96) != 96:
                # Darwin may remove task info just before waitpid sees an exit.
                try:
                    status = child.wait(timeout=0.03)
                except subprocess.TimeoutExpired:
                    return _REFUSED
            elif info[1] > 192 * 1024 * 1024:
                return "Stopped. Memory exceeded the 192 MiB threshold."
            elif ctypes.c_int32.from_buffer(info, 84).value > 8:
                return "Stopped. Thread limit exceeded."
        reads = [] if eof else [child.stdout]
        writes = [child.stdin] if ready and source and status is None else []
        readable, writable, _ = select.select(reads, writes, [], 0.005)
        if readable:
            chunk = os.read(child.stdout.fileno(), 4096)
            eof = not chunk
            output.extend(chunk)
            if not ready:
                if output == _READY:
                    output.clear()
                    ready = True
                elif not _READY.startswith(output):
                    return _REFUSED
            if len(output) > _MAX_OUTPUT:
                return "Stopped. Combined output exceeded 12 KiB.\n" + output[:_MAX_OUTPUT].decode("utf-8", "replace")
        if writable:
            source = source[os.write(child.stdin.fileno(), source[:4096]):]
            if not source:
                child.stdin.close()


def run_python(code: str) -> str:
    """Send only the approved source over stdin, never project paths or user settings."""
    if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8", "replace")) > 32768:
        return "Python run refused. Supply one nonempty script of at most 32 KiB."
    return _execute(code)


def _execute(code):
    try:
        binary = Path(sys.executable).resolve(strict=True)
        runtime = binary.parent.parent
        if (sys.platform != "darwin" or runtime.parent.name != "Engine"
                or binary != runtime / "bin/python3.12" or runtime.name != "python"):
            return _REFUSED
        lib = runtime / "lib/python3.12"
        if lib.resolve(strict=True) != lib:
            return _REFUSED
        pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
        cmd = ["/usr/bin/sandbox-exec", "-D", f"BIN={binary}", "-D", f"LIB={lib}",
               "-p", _PROFILE, str(binary), "-ISBu", "-c", _BOOT]
        with subprocess.Popen(cmd, cwd="/", env={}, close_fds=True, bufsize=0,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, start_new_session=True) as child:
            try:
                return _monitor(child, code.encode("utf-8"), pidinfo)
            finally:
                if child.poll() is None:
                    child.kill()
    except (OSError, AttributeError, ValueError, RuntimeError):
        return _REFUSED

# In-memory import hook. Only the captured Python sources are visible in the sandbox.
_SUITE = r"""
import importlib.abc, importlib.util, unittest, sys, traceback
class Loader(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self,fullname,path=None,target=None):
        if fullname in sources or fullname in packages:
            return importlib.util.spec_from_loader(fullname,self,is_package=fullname in packages)
    def create_module(self,spec):return None
    def exec_module(self,module):
        filename,code=sources.get(module.__name__,("placeholder/__init__.py",""))
        module.__file__=filename
        exec(compile(code,filename,'exec'),module.__dict__)
sys.meta_path.insert(0, Loader())
suite=unittest.TestSuite()
for name in test_names:
    suite.addTests(unittest.defaultTestLoader.loadTestsFromName(name))
result=unittest.TextTestRunner(verbosity=1).run(suite)
if not result.testsRun:raise SystemExit("No unittest cases discovered.")
if not result.wasSuccessful():raise SystemExit(1)
"""

def run_tests(root,ask):
    from context import Project, _FILE, _regular, _stamp, _LINE_SECRET
    import hashlib
    proj=Project(root)
    sources={}; packages=set(); tests=[]; manifest=[]; size=0
    for parts,folder,st in proj._walk((),time.monotonic()+3,9):
        if folder or not parts[-1].endswith('.py'):continue
        if len(sources)>=100 or st.st_size>180000 or size+st.st_size>512000:
            return "Test run skipped. Choose a smaller Python project (100 files, 180 KB per file, 512 KB total)."
        with proj._directory(parts[:-1]) as d:
            fd=os.open(parts[-1],_FILE,dir_fd=d)
            with os.fdopen(fd,'rb') as f:
                if not _regular(os.fstat(fd)) or _stamp(os.fstat(fd))!=_stamp(st):raise ValueError("Project changed. Try again.")
                raw=f.read(180001)
                if len(raw)!=st.st_size or _stamp(os.fstat(fd))!=_stamp(st):raise ValueError("File changed during capture.")
        name='/'.join(parts)
        code=raw.decode('utf-8-sig')
        if _LINE_SECRET.search(code) or 'PRIVATE KEY-----' in code:
            return "Test run skipped. A file appears to contain credentials. Use a clean test project."
        bits=list(parts[:-1])+[parts[-1][:-3]]
        if bits[0]=='src' and len(bits)>1: bits=bits[1:]
        init=bits[-1]=='__init__'
        if init: bits.pop()
        if not bits or not all(b.isidentifier() for b in bits):continue
        key='.'.join(bits)
        if key in sources:raise ValueError("Ambiguous Python module: "+key)
        sources[key]=(name,code)
        packages.update('.'.join(bits[:k]) for k in range(1,len(bits)+int(init)))
        if bits[-1].startswith('test') and not init: tests.append(key)
        size+=len(raw)
        manifest.append(name+'  '+hashlib.sha256(raw).hexdigest()[:10])
    if not tests:return "No unittest files named test*.py found in the bounded project scan. No tests ran."
    ask("Run project tests?",str(proj.root)+"\n\nRun Python unittest in isolation using only this snapshot and the standard library. No network, project disk access or edits. Review these files before allowing.\n\n"+'\n'.join(sorted(manifest)))
    return _execute('sources='+repr(sources)+'\npackages='+repr(packages)+'\ntest_names='+repr(sorted(tests))+'\n'+_SUITE)
