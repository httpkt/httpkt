"""The command the owner starts Verrun by, for every line that shows a command to run.

./verrun is right at the top of Verrun's own checkout. From another repository it is the name on PATH when
Verrun was started through one (a link or an alias target), else the launcher's full path. The launcher script
says how it was started; a process started any other way, the tests included, keeps ./verrun.
"""
from pathlib import Path
import shlex
import shutil

LOCAL = "./verrun"   # from the top of a source checkout
INSTALLED = "verrun"  # the command an installation puts on PATH
NAME = LOCAL


def cli():
    return NAME


def started_as(launcher, engine, cwd=None):
    """launcher: $0 of the launcher script. engine: Verrun's checkout. The command to show from cwd."""
    here = (Path.cwd() if cwd is None else Path(cwd)).resolve()
    if here == Path(engine).resolve():
        return LOCAL
    name = Path(launcher).name
    found = shutil.which(name)
    if found and Path(found).resolve() == (Path(engine) / "verrun").resolve():
        return name
    return shlex.quote(str(Path(engine) / "verrun"))


def use(name):
    global NAME
    NAME = name
