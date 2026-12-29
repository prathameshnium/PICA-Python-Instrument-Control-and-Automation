"""Every method called on an instrument handle must exist on that handle.

PyVISA sessions have query(), PyMeasure instruments have ask(). The wrong one
raises AttributeError, and inside a broad "except" that looks like a silent
instrument. This test finds it without running a program: it follows each
handle from where it is made (open_resource(), Keithley2400(), ...) through
assignments, attributes, arguments and return values of the same file, and
compares every attribute that is used with the real library class.

Static only: no hardware, no window, no program is imported.
"""
import ast
import functools
import glob
import os
import socket
import sys

import pytest

ROOT = os.environ.get("PICA_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Names that only an instrument handle has. A call of one of them on something
# whose type was not found is reported too, so that a handle cannot slip by.
IO_NAMES = {"ask", "query", "query_ascii_values", "query_binary_values", "read_stb",
            "wait_for_srq", "assert_trigger", "read_raw", "write_raw", "send_ifc"}


@functools.lru_cache(maxsize=200_000)
def source(node):
    return ast.unparse(node)


@functools.lru_cache(maxsize=None)
def library_attributes(kind):
    """Attributes of the real class, or None when the kind is not known."""
    import pyvisa
    from pyvisa import resources
    instance = {"_resource_name", "_session", "_resource_manager", "_logging_extra", "visalib"}
    if kind == "visa":
        # Any address may be typed in: GPIB (the lab's bus), USB, LAN, serial.
        return (set(dir(resources.GPIBInstrument)) | set(dir(resources.SerialInstrument))
                | set(dir(resources.USBInstrument)) | instance)
    if kind == "intfc":
        return set(dir(resources.GPIBInterface)) | instance
    if kind == "rm":
        return set(dir(pyvisa.ResourceManager)) | {"visalib", "session"}
    if kind == "socket":
        return set(dir(socket.socket))
    if kind == "adapter":
        from pymeasure.adapters import VISAAdapter
        # close: PyMeasure 0.10 has none, the PYMEASURE 0.10 BLOCK adds it (tests/test_pymeasure_versions.py).
        return set(dir(VISAAdapter)) | {"connection", "manager", "resource_name", "query_delay", "log", "close"}
    if kind.startswith("pm:"):
        from pymeasure.instruments import keithley
        return set(dir(getattr(keithley, kind[3:]))) | {"adapter", "name", "isShutdown", "SCPI", "log",
                                                               "preprocess_reply"}
    return None


LIBRARY = {"visa": "pyvisa GPIBInstrument", "intfc": "pyvisa GPIBInterface", "rm": "pyvisa ResourceManager",
           "socket": "socket.socket", "adapter": "pymeasure VISAAdapter",
           "dll": "gpib-32.dll"}


def library_name(kind):
    return "pymeasure " + kind[3:] if kind.startswith("pm:") else LIBRARY.get(kind, "this file: " + kind[4:])


class Cls:
    def __init__(self, node):
        self.node, self.name = node, node.name
        self.bases = [source(b).split(".")[-1] for b in node.bases]
        self.methods, self.attrs, self.names, self.subs = {}, {}, set(), []
        self.dynamic = False


class Program:
    """One file: its classes, functions and the types that flow through it."""

    def __init__(self, path):
        self.path = path
        with open(path, encoding="utf-8-sig") as f:
            self.tree = ast.parse(f.read())
        self.classes, self.returns, self.env, self.parent, self.owner = {}, {}, {}, {}, {}
        self.imports, self.funcs, self.changed, self.in_proxied = {}, {}, False, False
        self.module = self.tree
        self._collect(self.tree, None, None)
        for c in self.classes.values():
            for b in c.bases:
                if b in self.classes:
                    self.classes[b].subs.append(c.name)
        self.scopes = [self.tree] + list(self.owner)
        self.body = {s: list(self._own_nodes(s)) for s in self.scopes}
        for _ in range(12):
            self.changed = False
            for c in self.classes.values():
                for n in c.node.body:
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
                        self._add(c.attrs, n.targets[0].id, self.eval(n.value, self.tree))
            for s in self.scopes:
                self._run(s)
            if not self.changed:
                break

    # ------------------------------------------------------------- structure
    def _collect(self, node, scope, cls):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                c = self.classes.setdefault(child.name, Cls(child))
                self._collect(child, scope, c)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                self.parent[child], self.owner[child] = scope, cls
                self.env[child] = {}
                if not isinstance(child, ast.Lambda):
                    if cls is not None and isinstance(node, ast.ClassDef):
                        cls.methods[child.name] = child
                        cls.names.add(child.name)
                    else:
                        self.funcs.setdefault(child.name, []).append(child)
                self._collect(child, child, cls)
            else:
                if isinstance(node, ast.ClassDef) and cls is not None:
                    for t in ast.walk(child):
                        if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store):
                            cls.names.add(t.id)
                if isinstance(child, ast.ImportFrom):
                    for a in child.names:
                        self.imports[a.asname or a.name] = (child.module or "") + "." + a.name
                elif isinstance(child, ast.Import):
                    for a in child.names:
                        self.imports[a.asname or a.name.split(".")[0]] = a.name
                self._collect(child, scope, cls)
        self.env.setdefault(self.tree, {})

    def _own_nodes(self, scope):
        """Nodes of a scope, without those of functions inside it."""
        todo = list(ast.iter_child_nodes(scope))
        while todo:
            n = todo.pop(0)
            yield n
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                todo.extend(ast.iter_child_nodes(n))

    def family(self, name):
        """A class with its bases and everything derived from it."""
        seen, todo = [], [name]
        while todo:
            n = todo.pop()
            if n in self.classes and n not in seen:
                seen.append(n)
                todo += self.classes[n].bases
        out = list(seen)
        todo = [s for n in seen for s in self.classes[n].subs] if len(seen) == 1 else list(self.classes[name].subs)
        while todo:
            n = todo.pop()
            if n not in out:
                out.append(n)
                todo += self.classes[n].subs + [b for b in self.classes[n].bases if b in self.classes]
        return out

    # ----------------------------------------------------------------- types
    def _add(self, table, key, types):
        if types:
            old = table.setdefault(key, set())
            if not types <= old:
                old |= types
                self.changed = True

    def lookup(self, name, scope):
        s = scope
        while s is not None:
            if name in self.env[s]:
                return self.env[s][name]
            s = self.parent.get(s)
        if name in self.env[self.tree]:
            return self.env[self.tree][name]
        if name in self.classes:
            return {("class", name)}
        if name in self.funcs:
            return {("func", f) for f in self.funcs[name]}
        target = self.imports.get(name, "")
        if target.startswith("pymeasure.instruments") and name[0].isupper():
            return {("pmclass", target.split(".")[-1])}
        if target == "pyvisa.ResourceManager":
            return {("rmclass",)}
        if target in ("pyvisa", "socket", "ctypes") or name in ("pyvisa", "_pyvisa"):     # also when loaded late
            return {("module", target or "pyvisa")}
        return set()

    def member(self, kind, name):
        """Types of an attribute of one type."""
        if isinstance(kind, tuple):
            if kind == ("module", "pyvisa") and name == "ResourceManager":
                return {("rmclass",)}
            if kind[0] == "module" and (kind[1], name) in (("socket", "create_connection"), ("socket", "socket")):
                return {("makes", "socket")}
            if kind == ("module", "ctypes") and name in ("WinDLL", "CDLL"):
                return {("makes", "dll")}          # 32-bit gpib-32.dll programs
            if kind[0] == "class" and kind[1] in self.classes:
                return self.member("cls:" + kind[1], name)
            return set()
        if kind == "rm" and name in ("open_resource", "open_bare_resource"):
            return {("open",)}
        if kind == "adapter" and name == "connection":
            return {"visa"}
        if kind == "adapter" and name == "manager":
            return {"rm"}
        if kind.startswith("pm:") and name == "adapter":
            return {"adapter"}
        if not kind.startswith("cls:"):
            return set()
        out = set()
        for n in self.family(kind[4:]):
            c = self.classes[n]
            out |= c.attrs.get(name, set())
            if name in c.methods:
                f = c.methods[name]
                is_property = any("property" in source(d) or source(d).endswith((".getter", ".setter"))
                                  for d in f.decorator_list)
                out |= self.returns.get(f, set()) if is_property else {("method", f)}
        if not out:
            for proxied in self.proxied(kind):
                out |= self.member(proxied, name)
        return out

    def proxied(self, kind):
        """What __getattr__ of a wrapper hands on to: getattr(self.x, name)."""
        out = set()
        if self.in_proxied:                # __getattr__ itself reads self.x
            return out
        self.in_proxied = True
        try:
            for n in self.family(kind[4:]):
                f = self.classes[n].methods.get("__getattr__")
                for node in ast.walk(f) if f else ():
                    if isinstance(node, ast.Call) and source(node.func) == "getattr" and node.args:
                        out |= {t for t in self.eval(node.args[0], f) if isinstance(t, str) and t != kind}
        finally:
            self.in_proxied = False
        return out

    def eval(self, e, scope):
        if isinstance(e, ast.Name):
            return self.lookup(e.id, scope)
        if isinstance(e, ast.Attribute):
            out, owners = set(), self.eval(e.value, scope)
            for t in owners:
                out |= self.member(t, e.attr)
            if not owners and isinstance(e.value, ast.Attribute):
                # Came through a queue: what this name holds elsewhere in the file.
                for c in self.classes.values():
                    out |= {t for t in c.attrs.get(e.attr, ()) if isinstance(t, str)}
            return out
        if isinstance(e, ast.Call):
            return self.call(e, scope)
        if isinstance(e, ast.IfExp):
            tested = self.isinstance_of(e.test)
            if tested and source(e.body) == tested[0]:
                return {"cls:" + tested[1]} | self.eval(e.orelse, scope)
            return self.eval(e.body, scope) | self.eval(e.orelse, scope)
        if isinstance(e, ast.BoolOp):
            return set().union(*(self.eval(v, scope) for v in e.values))
        if isinstance(e, (ast.Tuple, ast.List)):
            items = tuple(frozenset(self.eval(v, scope)) for v in e.elts)
            return {("tuple", items)} if any(items) else set()
        if isinstance(e, ast.Subscript) and isinstance(e.value, ast.Attribute) and e.value.attr == "__dict__" \
                and isinstance(e.slice, ast.Constant):
            return set().union(*(self.member(t, e.slice.value) for t in self.eval(e.value.value, scope)), set())
        if isinstance(e, ast.Subscript):
            out = set()
            for t in self.eval(e.value, scope):
                if isinstance(t, tuple) and t[0] == "tuple":
                    i = e.slice.value if isinstance(e.slice, ast.Constant) and isinstance(e.slice.value, int) else None
                    out |= t[1][i] if i is not None and -len(t[1]) <= i < len(t[1]) else set().union(*t[1])
            return out
        if isinstance(e, ast.Lambda):
            return {("func", e)}
        if isinstance(e, ast.NamedExpr):
            return self.eval(e.value, scope)
        return set()

    def isinstance_of(self, e):
        """isinstance(x, C) with a class of this file -> ("x", "C")."""
        if isinstance(e, ast.Call) and source(e.func) == "isinstance" and len(e.args) == 2 \
                and source(e.args[1]) in self.classes:
            return source(e.args[0]), source(e.args[1])
        return None

    def call(self, e, scope):
        name = source(e.func)
        if name == "getattr" and len(e.args) >= 2 and isinstance(e.args[1], ast.Constant):
            out = set()
            for t in self.eval(e.args[0], scope):
                out |= self.member(t, str(e.args[1].value))
            return out
        if name.endswith("__new__") and len(e.args) == 1:
            return {"cls:" + t[1] for t in self.eval(e.args[0], scope) if isinstance(t, tuple) and t[0] == "class"}
        out = set()
        for t in self.eval(e.func, scope):
            if t == ("rmclass",):
                out.add("rm")
            elif t == ("open",):
                text = source(e.args[0]) if e.args else ""
                out.add("intfc" if "INTFC" in text else "visa")
            elif isinstance(t, tuple) and t[0] == "makes":
                out.add(t[1])
            elif isinstance(t, tuple) and t[0] == "pmclass":
                out.add("pm:" + t[1])
            elif isinstance(t, tuple) and t[0] == "class":
                out.add("cls:" + t[1])
                for n in self.family(t[1]):
                    if "__init__" in self.classes[n].methods:
                        self.bind(self.classes[n].methods["__init__"], e.args, e.keywords, scope, True)
            elif isinstance(t, tuple) and t[0] in ("func", "method"):
                self.bind(t[1], e.args, e.keywords, scope, t[0] == "method")
                out |= self.returns.get(t[1], set())
        # Callbacks: Thread(target=f, args=(...)), after(ms, f, a, b)
        for k in e.keywords:
            if k.arg == "target":
                args = next((x.value for x in e.keywords if x.arg == "args"), None)
                self.callback(k.value, args.elts if isinstance(args, (ast.Tuple, ast.List)) else [], scope)
        if name.endswith((".after", ".submit", "partial")):
            for i, a in enumerate(e.args):
                if isinstance(a, (ast.Name, ast.Attribute)):
                    self.callback(a, e.args[i + 1:], scope)
        return out

    def callback(self, target, args, scope):
        for t in self.eval(target, scope):
            if isinstance(t, tuple) and t[0] in ("func", "method"):
                self.bind(t[1], args, [], scope, t[0] == "method")

    def bind(self, f, args, keywords, scope, method):
        a = f.args
        names = [x.arg for x in a.posonlyargs + a.args]
        if method and not any(source(d) == "staticmethod" for d in getattr(f, "decorator_list", ())):
            names = names[1:]
        for n, v in zip(names, args):
            if isinstance(v, ast.Starred):
                break
            self._add(self.env[f], n, self.eval(v, scope))
        for k in keywords:
            if k.arg and k.arg in names + [x.arg for x in a.kwonlyargs]:
                self._add(self.env[f], k.arg, self.eval(k.value, scope))

    def set_member(self, owner, name, types, scope):
        for t in self.eval(owner, scope):
            if isinstance(t, str) and t.startswith("cls:"):
                self.classes[t[4:]].names.add(name)
                self._add(self.classes[t[4:]].attrs, name, types)

    def store(self, target, types, scope):
        if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) \
                and isinstance(target.value, ast.Attribute) and target.value.attr == "__dict__":
            self.set_member(target.value.value, target.slice.value, types, scope)
            return
        if not types:
            return
        if isinstance(target, ast.Name):
            self._add(self.env[scope], target.id, types)
        elif isinstance(target, ast.Attribute):
            for t in self.eval(target.value, scope):
                if isinstance(t, str) and t.startswith("cls:"):
                    self._add(self.classes[t[4:]].attrs, target.attr, types)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for t in types:
                if isinstance(t, tuple) and t[0] == "tuple" and len(t[1]) == len(target.elts):
                    for x, y in zip(target.elts, t[1]):
                        self.store(x, set(y), scope)

    def _run(self, scope):
        cls = self.owner.get(scope)
        if cls is not None and cls.methods.get(getattr(scope, "name", None)) is scope and scope.args.args:
            marks = {source(d) for d in scope.decorator_list}
            if "staticmethod" not in marks:
                self._add(self.env[scope], scope.args.args[0].arg,
                          {("class", cls.name) if "classmethod" in marks else "cls:" + cls.name})
        if isinstance(scope, ast.Lambda):
            self._add(self.returns, scope, self.eval(scope.body, scope))
        for n in self.body[scope]:
            if isinstance(n, ast.Assign):
                types = self.eval(n.value, scope)
                for t in n.targets:
                    self.names_of(t, scope)
                    if isinstance(t, (ast.Tuple, ast.List)) and isinstance(n.value, (ast.Tuple, ast.List)) \
                            and len(t.elts) == len(n.value.elts):
                        for x, v in zip(t.elts, n.value.elts):
                            self.store(x, self.eval(v, scope), scope)
                    else:
                        self.store(t, types, scope)
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)):
                self.names_of(n.target, scope)
                if n.value is not None:
                    self.store(n.target, self.eval(n.value, scope), scope)
            elif isinstance(n, ast.AugAssign):
                self.names_of(n.target, scope)
            elif isinstance(n, ast.Return) and n.value is not None:
                self._add(self.returns, scope, self.eval(n.value, scope))
            elif isinstance(n, (ast.For, ast.comprehension)):
                for t in self.eval(n.iter, scope):
                    if isinstance(t, tuple) and t[0] == "tuple":
                        for item in t[1]:
                            self.store(n.target, set(item), scope)
            elif isinstance(n, ast.With):
                for w in n.items:
                    if w.optional_vars is not None:
                        self.store(w.optional_vars, self.eval(w.context_expr, scope), scope)
            elif isinstance(n, ast.Call):
                self.call(n, scope)
                if source(n.func) == "object.__setattr__" and len(n.args) == 3 and isinstance(n.args[1], ast.Constant):
                    self.set_member(n.args[0], n.args[1].value, self.eval(n.args[2], scope), scope)
                if source(n.func) == "setattr" and n.args:
                    for t in self.eval(n.args[0], scope):
                        if isinstance(t, str) and t.startswith("cls:"):
                            self.classes[t[4:]].dynamic = True

    def names_of(self, target, scope):
        """Remember that self.x is assigned somewhere, whatever its type."""
        for t in target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]:
            if isinstance(t, ast.Attribute):
                for k in self.eval(t.value, scope):
                    if isinstance(k, str) and k.startswith("cls:"):
                        self.classes[k[4:]].names.add(t.attr)

    # ----------------------------------------------------------------- check
    def attributes(self, kind):
        """What a type offers, or None when that cannot be told."""
        if not kind.startswith("cls:"):
            return library_attributes(kind)
        out = set(dir(object)) | {"__dict__"}
        for n in self.family(kind[4:]):
            c = self.classes[n]
            if c.dynamic or any(b not in self.classes and b != "object" for b in c.bases):
                return None
            out |= c.names | set(c.attrs)
        for p in self.proxied(kind):
            out |= self.attributes(p) or set()
        return out

    def wrappers(self):
        """Classes of this file that hold a handle (not the windows)."""
        out = set()
        for _ in range(4):
            for n, c in self.classes.items():
                held = {t for a in c.attrs.values() for t in a if isinstance(t, str)}
                if held & ({"visa", "socket", "adapter", "dll"} | {t for t in held if t.startswith("pm:")}
                           | {"cls:" + w for w in out}):
                    out.add(n)
        return {n for n in out if not any("tk" in source(b) for b in self.classes[n].node.bases)
                and "root" not in self.classes[n].names}

    def uses(self):
        """-> (receiver text, kind, attribute, line, exists, guarded)."""
        wrappers = {"cls:" + n for n in self.wrappers()}
        for scope in self.scopes:
            guards, tested = set(), {}
            for n in self.body[scope]:
                if self.isinstance_of(n):
                    tested.setdefault(self.isinstance_of(n)[0], set()).add("cls:" + self.isinstance_of(n)[1])
                if isinstance(n, ast.Call) and source(n.func) in ("hasattr", "getattr") and len(n.args) > 1:
                    guards.add((source(n.args[0]), source(n.args[1]).strip("'\"")))
            for n in self.body[scope]:
                if isinstance(n, ast.Attribute):
                    recv, attr, guarded = n.value, n.attr, False
                elif isinstance(n, ast.Call) and source(n.func) == "getattr" and len(n.args) > 1 \
                        and isinstance(n.args[1], ast.Constant):
                    recv, attr, guarded = n.args[0], str(n.args[1].value), len(n.args) > 2
                else:
                    continue
                text = source(recv)
                guarded = guarded or (text, attr) in guards
                kinds = {t for t in self.eval(recv, scope) if isinstance(t, str)}
                fakes = {k for k in kinds if k.startswith("cls:Fake")}      # stand-ins of a self-test
                if fakes and attr not in IO_NAMES | {"read", "write", "clear", "close"}:
                    continue
                kinds -= fakes
                seen = bool(fakes)
                over = {p for k in kinds if k.startswith("cls:") for p in self.proxied(k)
                        if attr in (self.attributes(k) or ())}      # wrapper in the place of the bare session
                guarded = guarded or any(attr in (self.attributes(k) or ()) for k in tested.get(text, ()))
                for k in sorted(kinds):
                    if k.startswith("cls:") and k not in wrappers:
                        seen = True
                        continue
                    known = self.attributes(k)
                    seen = True
                    if known is None or k in over and attr not in known:
                        continue
                    # the write that creates an attribute of a wrapper is no use of it
                    if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and k.startswith("cls:"):
                        continue
                    yield text, k, attr, n.lineno, attr in known, guarded
                if not seen and attr in IO_NAMES and isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
                    yield text, "?", attr, n.lineno, True, guarded


def programs():
    files = glob.glob(os.path.join(ROOT, "pica", "**", "*.py"), recursive=True)
    return sorted(os.path.relpath(f, ROOT).replace("\\", "/") for f in files
                  if not {"_history", "staging", "__pycache__"} & set(f.replace("\\", "/").split("/")))


CCR = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
LAKE_CCR = "pica/lakeshore/T_Sensing_CCR_GUI.py"
# Looked at by hand and right: say why.
KNOWN_OK = {
    # self.ls340 is an LS340Reader when the LS350 heats and an LS340SameSessionReader
    # when the LS340 heats; these lines run only in the first case (heat_dev == "LS350").
    (CCR, "self.ls340", "try_connect"), (CCR, "self.ls340", "clear_status"),
    (CCR, "self.ls340", "get_heater_range"), (CCR, "self.ls340", "ensure_heater_off"),
    (CCR, "ls340", "ensure_heater_off"),
    # last_resort_ifc() of the CCR COMMON BLOCK: not called in the two Lake Shore programs.
    (CCR, "inst", "query"), (CCR, "intfc", "send_ifc"),
    (LAKE_CCR, "inst", "query"), (LAKE_CCR, "intfc", "send_ifc"),
}


def problems(rel):
    out = []
    for recv, kind, attr, line, exists, guarded in Program(os.path.join(ROOT, rel)).uses():
        if (rel, recv, attr) in KNOWN_OK:
            continue
        if not exists and not guarded:
            out.append(f"{rel}:{line}: {recv}.{attr} does not exist on {library_name(kind)}")
        elif kind == "?" and not guarded:
            out.append(f"{rel}:{line}: cannot tell what {recv} is ({recv}.{attr})")
    return sorted(set(out))


@pytest.mark.parametrize("rel", programs())
def test_methods_exist_on_the_handle(rel):
    found = problems(rel)
    assert not found, "\n".join(found)


BUG = '''
import pyvisa
from pymeasure.instruments.keithley import Keithley2400

def connect(rm, address):
    dev = rm.open_resource(address)
    return dev, dev.query("*IDN?")

class Gui:
    def run(self):
        keithley, idn = connect(pyvisa.ResourceManager(), "GPIB0::27::INSTR")
        smu = Keithley2400("GPIB0::24::INSTR")
        try:
            keithley.ask(":OUTP?")
            smu.query(":OUTP?")
        except Exception:
            pass
        smu.ask(":OUTP?"), keithley.query(":OUTP?"), smu.adapter.connection.query("*IDN?")
'''


def test_it_finds_the_mistake(tmp_path):
    path = tmp_path / "bug.py"
    path.write_text(BUG, encoding="utf-8")
    bad = [(u[0], u[2]) for u in Program(str(path)).uses() if not u[4]]
    assert bad == [("keithley", "ask"), ("smu", "query")]


if __name__ == "__main__":
    total = 0
    for name in sys.argv[1:] or programs():
        for text in problems(name):
            total += 1
            print(text)
    print(total, "findings in", len(sys.argv[1:] or programs()), "programs")
