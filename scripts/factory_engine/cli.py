"""The command the owner starts Factory by, for every line that shows a command to run.

./factory is right at the top of Factory's own checkout. From another repository it is the name on PATH when
Factory was started through one (a link or an alias target), else the launcher's full path. The launcher script
says how it was started; a process started any other way, the tests included, keeps ./factory.
"""
from pathlib import Path
import shlex
import shutil

LOCAL = "./factory"
NAME = LOCAL


def cli():
    return NAME


def started_as(launcher, engine, cwd=None):
    """launcher: $0 of the launcher script. engine: Factory's checkout. The command to show from cwd."""
    here = (Path.cwd() if cwd is None else Path(cwd)).resolve()
    if here == Path(engine).resolve():
        return LOCAL
    name = Path(launcher).name
    found = shutil.which(name)
    if found and Path(found).resolve() == (Path(engine) / "factory").resolve():
        return name
    return shlex.quote(str(Path(engine) / "factory"))


def use(name):
    global NAME
    NAME = name
