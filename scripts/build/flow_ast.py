"""Read Python source without executing the project or importing its modules."""
import ast
import json
import sys
import tokenize


def analyze(path):
    with tokenize.open(path) as stream:
        tree = ast.parse(stream.read())
    methods, aliases, classes = [], {}, {}
    for item in ast.walk(tree):
        if isinstance(item, ast.ImportFrom):
            for alias in item.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(item, ast.ClassDef):
            classes[item.name] = {fn.name for fn in item.body if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}

    class Calls(ast.NodeVisitor):
        owner = ""
        def __init__(self):
            self.active = {"name": "<módulo>", "line": 1, "uses": []}
            self.start = self.active
            self.instances = {}

        def visit_ClassDef(self, node):
            before = self.owner
            self.owner = node.name
            self.generic_visit(node)
            self.owner = before

        def visit_FunctionDef(self, node):
            old, instances = self.active, self.instances
            self.instances = {}
            self.active = {"name": (self.owner+"." if self.owner else "")+node.name, "line": node.lineno, "uses": []}
            methods.append(self.active)
            for child in node.body:
                self.visit(child)
            self.active, self.instances = old, instances

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, node):
            if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
                for var in node.targets:
                    if isinstance(var, ast.Name):
                        self.instances[var.id] = node.value.func.id
            self.generic_visit(node)

        def visit_Call(self, node):
            self.generic_visit(node)
            fn = node.func
            if isinstance(fn, ast.Name):
                name = aliases.get(fn.id, fn.id)
                if name in classes:
                    name += ".__init__"
            elif isinstance(fn, ast.Attribute):
                name = fn.attr
                if isinstance(fn.value, ast.Name):
                    var = fn.value.id
                    prefix = self.owner if var in ("self", "cls") else self.instances.get(var, "")
                    if prefix:
                        name = prefix + "." + name
            else:
                return
            if self.active is self.start and not self.active["uses"]:
                self.active["line"] = node.lineno
            if name not in self.active["uses"]:
                self.active["uses"].append(name)

    calls = Calls()
    calls.visit(tree)
    if calls.start["uses"]:
        methods.insert(0, calls.start)
    return methods


for line in sys.stdin.buffer:
    try:
        print(json.dumps(analyze(json.loads(line))), flush=True)
    except (OSError, ValueError, SyntaxError, RecursionError, LookupError):
        print("null", flush=True)
