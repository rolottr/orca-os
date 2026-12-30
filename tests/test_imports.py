"""Every name a module imports still refers to what it imported.

A later import or definition of the same name silently replaces the first, so
callers reach the wrong function. transaction.apply once called the profile
validator instead of the package resolver this way, which stopped every
package change with INVALID-PROFILE.

- Every Python file and script of OrcaOS outside tests, including the setup
  entry points (first boot, enrollment, seed bootstrap, preinstalled
  activation, the orcaos CLI, rollback and updates), is parsed: no top-level
  import may be bound again by another import, definition or assignment.
- Every module that loads on any host is imported, and each of its
  top-level import bindings is compared with the object it names.
"""
import ast
import importlib
import importlib.util
from pathlib import Path
import unittest

from tests.support import ROOT

FOLDERS = ("bin", "e2e", "guest", "orcaos", "setup", "stick", "tools", "vm")
# Modules that only run in a guest or as a script: they read guest files or
# parse arguments when imported. The source check covers them.
GUEST_ONLY = ("orcaos.desktop", "vm.prepare", "vm.seed")


def python_files():
    """Every Python file and extensionless Python script outside tests."""
    found = []
    for folder in FOLDERS:
        for path in sorted((ROOT/folder).rglob("*")):
            if not path.is_file() or path.name.startswith("test_") or "__pycache__" in path.parts:
                continue
            if path.suffix == ".py":
                found.append(path)
            elif not path.suffix:
                try:
                    ast.parse(path.read_text())
                except (SyntaxError, UnicodeDecodeError, ValueError):
                    continue
                found.append(path)
    return found


def bound(node):
    """Names a top-level statement binds."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.ImportFrom):
        return [a.asname or a.name for a in node.names if a.name != "*"]
    if isinstance(node, ast.Import):
        # import a.b and import a.c both bind the same package a.
        return [a.asname or a.name for a in node.names if a.asname or "." not in a.name]
    targets = node.targets if isinstance(node, ast.Assign) else \
        [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else []
    names = []
    while targets:
        target = targets.pop()
        # x.attribute = ... and x[key] = ... change an object, they do not bind x.
        if isinstance(target, ast.Name):
            names.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            targets.extend(target.elts)
        elif isinstance(target, ast.Starred):
            targets.append(target.value)
    return names


def bindings(path, package):
    """(bound name, source module, attribute or None for a module) for each top-level import."""
    found = []
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.ImportFrom):
            source = importlib.util.resolve_name("."*node.level+(node.module or ""), package) \
                if node.level else node.module
            for alias in node.names:
                if alias.name != "*":
                    found.append((alias.asname or alias.name, source, alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    found.append((alias.asname, alias.name, None))
    return found


class ImportBindings(unittest.TestCase):
    def test_no_imported_name_is_bound_again(self):
        files = python_files()
        names = {p.relative_to(ROOT).as_posix() for p in files}
        for entry in ("orcaos/transaction.py", "orcaos/cli.py", "orcaos/recovery.py", "orcaos/preinstall.py",
                      "vm/firstboot.py", "stick/enroll.py", "vm/seed/bootstrap.py", "bin/orcaos",
                      "bin/orcaos-start", "bin/orcaos-vm", "guest/server", "tools/verify-release"):
            self.assertIn(entry, names)
        for path in files:
            imported = {}
            for node in ast.parse(path.read_text()).body:
                for name in bound(node):
                    with self.subTest(file=path.relative_to(ROOT).as_posix(), name=name, line=node.lineno):
                        self.assertNotIn(name, imported, f"imported on line {imported.get(name)}, bound "
                                                         f"again on line {node.lineno}")
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    imported.update({name: node.lineno for name in bound(node)})

    def test_loaded_modules_keep_what_they_imported(self):
        checked = []
        for path in sorted((ROOT/"orcaos").rglob("*.py"))+sorted((ROOT/"vm").rglob("*.py")):
            relative = path.relative_to(ROOT).with_suffix("")
            name = ".".join(relative.parts)
            if name.endswith(".__init__"):
                name = name[:-len(".__init__")]
            if path.name.startswith("test_") or name.startswith(GUEST_ONLY):
                continue
            module = importlib.import_module(name)
            package = name if path.name == "__init__.py" else name.rpartition(".")[0]
            for bound_name, source, attribute in bindings(path, package):
                with self.subTest(module=name, name=bound_name):
                    origin = importlib.import_module(source)
                    expected = origin if attribute is None else getattr(origin, attribute, None)
                    if expected is None and attribute is not None:
                        expected = importlib.import_module(source+"."+attribute)
                    self.assertIs(getattr(module, bound_name), expected,
                                  f"{bound_name} no longer refers to {source}.{attribute or ''}")
            checked.append(name)
        for entry in ("orcaos.transaction", "orcaos.cli", "orcaos.recovery", "orcaos.preinstall",
                      "vm.firstboot", "vm.launch", "vm.backup"):
            self.assertIn(entry, checked)


if __name__ == "__main__":
    unittest.main()
