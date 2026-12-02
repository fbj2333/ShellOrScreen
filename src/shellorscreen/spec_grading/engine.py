"""One evaluator for every terminal-state specification.

Expressions are interpreted, not passed to Python eval. Missing observations are
unknown, never false or an empty collection. A known failed conjunct establishes
failure even when another conjunct is unknown.
"""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import shlex
import unicodedata


@dataclass(frozen=True)
class Unknown:
    reasons: tuple[str, ...]

    def __bool__(self):
        raise TypeError('An unobserved fact has no truth value')


def unknown(*items):
    return Unknown(tuple(dict.fromkeys(str(x) for x in items)))


def merge_unknown(values):
    return unknown(*(r for v in values if isinstance(v, Unknown) for r in v.reasons))


def nested_unknown(value):
    if isinstance(value,Unknown):return [value]
    if isinstance(value,dict):return [v for x in value.values() for v in nested_unknown(x)]
    if isinstance(value,(list,tuple)):return [v for x in value for v in nested_unknown(x)]
    return []


def conjunction(values):
    values = list(values)
    if any(v is False for v in values):
        return False
    if any(isinstance(v, Unknown) for v in values):
        return merge_unknown(values)
    return all(v is True for v in values)


def disjunction(values):
    values = list(values)
    if any(v is True for v in values):
        return True
    if any(isinstance(v, Unknown) for v in values):
        return merge_unknown(values)
    return any(v is True for v in values)


def prose(value):
    """Whitespace and sentence-ending punctuation, not internal identifiers."""
    text=re.sub(r'\s+', ' ', unicodedata.normalize('NFC', str(value))).strip()
    text=re.sub(r'\s+([,.;:!?，。；：！？])',r'\1',text)
    return text.rstrip('.。!！?？').rstrip()


def python_tree(value):
    tree = ast.parse(value)
    class Normalize(ast.NodeTransformer):
        def visit_FunctionDef(self, node):
            self.generic_visit(node)
            if node.name.startswith('test_'):
                node.name = 'test__name_not_requested'
            return node
        def visit_Import(self, node):
            node.names.sort(key=lambda x:(x.name,x.asname or ''))
            return node
        visit_ImportFrom = visit_Import
    tree = Normalize().visit(tree)
    # Only order of the import statements is ignored. All executable statements,
    # assertions, decorators and import bindings remain in the representation.
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if isinstance(body, list):
            imports = sorted((x for x in body if isinstance(x,(ast.Import,ast.ImportFrom))), key=ast.dump)
            other = [x for x in body if not isinstance(x,(ast.Import,ast.ImportFrom))]
            node.body = imports + other
    return ast.dump(tree, include_attributes=False)


def canonical(value, kind='exact'):
    if isinstance(value, Unknown):
        return value
    if kind == 'exact':
        return value
    if kind == 'prose':
        return prose(value)
    if kind == 'display_name':
        return prose(value).casefold()
    if kind == 'prose_tree':
        if isinstance(value, dict):
            return {k:canonical(v,kind) for k,v in value.items()}
        if isinstance(value, list):
            return [canonical(v,kind) for v in value]
        return prose(value) if isinstance(value,str) else value
    if kind == 'number':
        try:return Decimal(str(value).replace(',',''))
        except InvalidOperation:return value
    if kind == 'json':
        return json.loads(value) if isinstance(value,str) else value
    if kind == 'python':
        return python_tree(value)
    if kind == 'shell':
        return shlex.split(value)
    if kind.startswith('bag:'):
        child = kind.split(':',1)[1]
        return Counter(equality_key(canonical(v,child)) for v in value)
    raise ValueError('Unknown equality: '+kind)


def equality_key(value):
    """Hash a value with the same numeric equality as ordinary comparisons."""
    if isinstance(value,dict):
        return ('mapping',tuple(sorted((equality_key(k),equality_key(v))for k,v in value.items())))
    if isinstance(value,(list,tuple)):
        return ('sequence',tuple(equality_key(v)for v in value))
    if isinstance(value,bool):return ('bool',value)
    if isinstance(value,(int,float,Decimal)):
        return ('number',Decimal(str(value)))
    return (type(value).__name__,value)


def eq(left, right, kind='exact'):
    missing=nested_unknown(left)+nested_unknown(right)
    if missing:return merge_unknown(missing)
    try:return canonical(left,kind) == canonical(right,kind)
    except (ValueError,TypeError,SyntaxError):return False


def subset(actual, expected, kind='exact'):
    if isinstance(actual,Unknown) or isinstance(expected,Unknown):
        return merge_unknown([actual,expected])
    if isinstance(expected,dict):
        if not isinstance(actual,dict):return False
        return conjunction(subset(actual.get(k,unknown('missing field '+k)),v,kind) for k,v in expected.items())
    return eq(actual,expected,kind)


def get(value,key,default=None):
    if isinstance(value,Unknown):return value
    if isinstance(value,dict):return value.get(key,unknown('missing '+str(key)))
    if isinstance(value,(list,tuple)) and isinstance(key,int):
        return value[key] if -len(value)<=key<len(value) else unknown('missing index '+str(key))
    return unknown('cannot read '+str(key))


def coalesce(*values):
    for v in values:
        if not isinstance(v,Unknown) and v is not None:return v
    return merge_unknown(values) if any(isinstance(v,Unknown) for v in values) else None


def present(value):
    if isinstance(value,Unknown):return value
    return value is not None and value != '' and value != [] and value != {}


def contains(text, part, kind='prose'):
    if isinstance(text,Unknown) or isinstance(part,Unknown):return merge_unknown([text,part])
    if text is None:return False
    return canonical(part,kind) in canonical(text,kind)


def match(pattern,value):
    if isinstance(value,Unknown):return value
    return bool(re.search(pattern,str(value or ''),re.I|re.M))


def values(value):return list(value.values())
def keys(value):return list(value.keys())
def pick(value, names):return {k:get(value,k) for k in names}
def lines(value):return [v for v in str(value or '').splitlines() if v.strip()]
def flatten(values):return [x for v in values for x in v]
def unique(values):return list(dict.fromkeys(values))
def sort(values):return sorted(values,key=lambda x:json.dumps(x,sort_keys=True,default=str))


FUNCTIONS = {
    'eq':eq, 'subset':subset, 'get':get, 'coalesce':coalesce,
    'present':present, 'contains':contains, 'match':match,
    'all':conjunction, 'any':disjunction, 'len':len, 'values':values,
    'keys':keys, 'pick':pick, 'lines':lines, 'flatten':flatten,
    'unique':unique, 'sorted':sort, 'json':json.loads, 'str':str,
    'number':lambda v:canonical(v,'number'), 'normalize':canonical,
    'lower':lambda v:str(v).lower(), 'sum':sum, 'abs':abs,
}


class Expression:
    def __init__(self, env):self.env=env

    def evaluate(self, text):
        return self.node(ast.parse(text,mode='eval').body,self.env)

    def node(self,n,env):
        if isinstance(n,ast.Constant):return n.value
        if isinstance(n,ast.Name):return env.get(n.id,unknown(n.id))
        if isinstance(n,ast.Attribute):
            value=self.node(n.value,env)
            if isinstance(value,Unknown):return value
            if not isinstance(value,dict):return unknown(ast.unparse(n))
            return value.get(n.attr,unknown(ast.unparse(n)))
        if isinstance(n,ast.Subscript):
            value,index=self.node(n.value,env),self.node(n.slice,env)
            if isinstance(value,Unknown) or isinstance(index,Unknown):return merge_unknown([value,index])
            if isinstance(index,slice):return value[index]
            return get(value,index)
        if isinstance(n,ast.Slice):
            return slice(*(self.node(x,env) if x else None for x in (n.lower,n.upper,n.step)))
        if isinstance(n,(ast.List,ast.Tuple,ast.Set)):
            return [self.node(x,env) for x in n.elts]
        if isinstance(n,ast.Dict):
            return {self.node(k,env):self.node(v,env) for k,v in zip(n.keys,n.values)}
        if isinstance(n,ast.BoolOp):
            result=[self.node(x,env) for x in n.values]
            return (conjunction if isinstance(n.op,ast.And) else disjunction)(result)
        if isinstance(n,ast.UnaryOp):
            v=self.node(n.operand,env)
            if isinstance(v,Unknown):return v
            if isinstance(n.op,ast.Not):return not v
            if isinstance(n.op,ast.USub):return -v
        if isinstance(n,ast.BinOp):
            left,right=self.node(n.left,env),self.node(n.right,env)
            if isinstance(left,Unknown) or isinstance(right,Unknown):return merge_unknown([left,right])
            if isinstance(n.op,ast.Add):return left+right
            if isinstance(n.op,ast.Sub):return left-right
            if isinstance(n.op,ast.Mult):return left*right
        if isinstance(n,ast.Compare):
            vals=[self.node(n.left,env),*(self.node(x,env) for x in n.comparators)]
            if any(isinstance(x,Unknown) for x in vals):return merge_unknown(vals)
            results=[]
            for op,l,r in zip(n.ops,vals,vals[1:]):
                if isinstance(op,ast.Eq):v=l==r
                elif isinstance(op,ast.NotEq):v=l!=r
                elif isinstance(op,ast.Gt):v=l>r
                elif isinstance(op,ast.GtE):v=l>=r
                elif isinstance(op,ast.Lt):v=l<r
                elif isinstance(op,ast.LtE):v=l<=r
                elif isinstance(op,ast.In):v=l in r
                elif isinstance(op,ast.NotIn):v=l not in r
                elif isinstance(op,ast.Is):v=l is r
                elif isinstance(op,ast.IsNot):v=l is not r
                else:raise ValueError(ast.dump(op))
                results.append(v)
            return conjunction(results)
        if isinstance(n,ast.IfExp):
            test=self.node(n.test,env)
            if isinstance(test,Unknown):return test
            return self.node(n.body if test else n.orelse,env)
        if isinstance(n,(ast.ListComp,ast.GeneratorExp)):
            scopes=[env]
            for gen in n.generators:
                if not isinstance(gen.target,ast.Name):raise ValueError('Comprehension must bind one name')
                new=[]
                for scope in scopes:
                    items=self.node(gen.iter,scope)
                    if isinstance(items,Unknown):return items
                    if items is None:return unknown(ast.unparse(gen.iter))
                    for item in items:
                        child=dict(scope,**{gen.target.id:item})
                        include=conjunction(self.node(x,child) for x in gen.ifs)
                        if isinstance(include,Unknown):return include
                        if include:new.append(child)
                scopes=new
            return [self.node(n.elt,scope) for scope in scopes]
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in FUNCTIONS:
            args=[self.node(x,env) for x in n.args]
            if n.keywords:raise ValueError('Keyword calls are not part of the specification language')
            if n.func.id not in ('coalesce','all','any','get') and any(isinstance(x,Unknown) for x in args):return merge_unknown(args)
            if n.func.id in ('all','any') and isinstance(args[0],Unknown):return args[0]
            try:return FUNCTIONS[n.func.id](*args)
            except (KeyError,TypeError,ValueError,IndexError) as error:
                return unknown(ast.unparse(n)+': '+str(error))
        raise ValueError('Unsupported specification expression: '+ast.dump(n))


def load_spec(template,root=None):
    root=Path(root) if root else Path(__file__).with_name('specifications')
    return json.loads((root/(template+'.json')).read_text())


def evaluate_spec(spec, observations):
    expr=Expression(observations)
    clauses={}
    for section in ('business','allowed_changes','background_protection'):
        for clause in spec[section]:
            result=expr.evaluate(clause['expression'])
            if not isinstance(result,(bool,Unknown)):
                raise ValueError(clause['id']+' does not return a condition')
            clauses[clause['id']]={'value':None if isinstance(result,Unknown) else result,
                'missing':list(result.reasons) if isinstance(result,Unknown) else [],
                'section':section,'statement':clause['statement'],'basis':clause['basis']}
    truth={k:(unknown(*v['missing']) if v['value'] is None else v['value']) for k,v in clauses.items()}
    result=Expression(truth).evaluate(spec['accept'])
    return {'specification':spec['id'],'revision':spec['revision'],
        'success':None if isinstance(result,Unknown) else result,
        'status':'missing_evidence' if isinstance(result,Unknown) else ('pass' if result else 'fail'),
        'failed_clauses':[k for k,v in clauses.items() if v['value'] is False],
        'missing_clauses':[k for k,v in clauses.items() if v['value'] is None],
        'clauses':clauses}
