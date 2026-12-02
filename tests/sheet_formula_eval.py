"""Tiny evaluator for the subset of Google Sheets formula syntax used in template.py (tests only)."""
import math
import operator
import re

TOK = re.compile(r'\s*(?:(\d+\.?\d*(?:E\d+)?)|("[^"]*")|(<=|>=|<>|[=<>+\-*/(),])|([A-Za-z_][A-Za-z0-9_]*))')

OPS = {"=": operator.eq, "<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge,
       "<>": operator.ne}


def tokenize(s):
    pos, out = 0, []
    while pos < len(s):
        m = TOK.match(s, pos)
        if not m or m.end() == pos:
            raise SyntaxError(s[pos:pos + 20])
        num, st, op, name = m.groups()
        out.append(("n", float(num)) if num else ("s", st[1:-1]) if st else ("o", op) if op else ("id", name))
        pos = m.end()
    return out


class Ev:
    def __init__(self, toks, cells):
        self.t, self.i, self.cells, self.env = toks, 0, cells, [{}]

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def eat(self, v=None):
        tok = self.t[self.i]
        if v is not None and tok[1] != v:
            raise SyntaxError(f"expected {v}, got {tok}")
        self.i += 1
        return tok

    def expr(self):
        a = self.add()
        while self.peek()[1] in ("=", "<", ">", "<=", ">=", "<>"):
            op = self.eat()[1]
            b = self.add()
            a = OPS[op](a, b)
        return a

    def add(self):
        a = self.mul()
        while self.peek()[1] in ("+", "-"):
            op = self.eat()[1]
            b = self.mul()
            a = a + b if op == "+" else a - b
        return a

    def mul(self):
        a = self.unary()
        while self.peek()[1] in ("*", "/"):
            op = self.eat()[1]
            b = self.unary()
            a = a * b if op == "*" else a / b
        return a

    def unary(self):
        if self.peek()[1] == "-":
            self.eat()
            return -self.unary()
        return self.atom()

    def args_raw(self):
        """Return list of (start,end) token spans for lazy evaluation."""
        self.eat("(")
        spans, depth, start = [], 0, self.i
        while True:
            k, v = self.t[self.i]
            if v == "(":
                depth += 1
            elif v == ")":
                if depth == 0:
                    spans.append((start, self.i))
                    self.i += 1
                    return spans
                depth -= 1
            elif v == "," and depth == 0:
                spans.append((start, self.i))
                start = self.i + 1
            self.i += 1

    def ev_span(self, span):
        save = self.i
        self.i = span[0]
        v = self.expr()
        assert self.i == span[1], (self.i, span)
        self.i = save
        return v

    def atom(self):
        k, v = self.eat()
        if k in ("n", "s"):
            return v
        if v == "(":
            r = self.expr()
            self.eat(")")
            return r
        if k == "id":
            if self.peek()[1] == "(":
                return self.call(v.upper())
            for env in reversed(self.env):
                if v in env:
                    return env[v]
            if v == "TRUE":
                return True
            c = self.cells.get(v, "")
            return c
        raise SyntaxError(v)

    def call(self, fn):
        sp = self.args_raw()
        e = self.ev_span
        if fn == "IF":
            return e(sp[1]) if e(sp[0]) else (e(sp[2]) if len(sp) > 2 else False)
        if fn == "IFS":
            for j in range(0, len(sp), 2):
                if e(sp[j]):
                    return e(sp[j + 1])
            raise ValueError("IFS no match")
        if fn == "OR":
            return any(e(s) for s in sp)
        if fn == "MAX":
            return max(e(s) for s in sp)
        if fn == "ROUNDUP":
            return math.ceil(e(sp[0]) - 1e-9)
        if fn == "LET":
            self.env.append({})
            for j in range(0, len(sp) - 1, 2):
                name = self.t[sp[j][0]][1]
                self.env[-1][name] = e(sp[j + 1])
            r = e(sp[-1])
            self.env.pop()
            return r
        raise NameError(fn)


def evaluate(formula: str, cells: dict):
    ev = Ev(tokenize(formula.lstrip("=")), cells)
    return ev.expr()
