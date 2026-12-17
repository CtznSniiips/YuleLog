import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")

# The plugin is a package that uses relative imports; expose src/ as package "yulelog".
_pkgroot = tempfile.mkdtemp(prefix="yulelog-pkg-")
os.symlink(os.path.abspath(SRC), os.path.join(_pkgroot, "yulelog"))
sys.path.insert(0, _pkgroot)
sys.path.insert(0, SRC)          # worker-side modules import "engine" top-level
sys.path.insert(0, HERE)
