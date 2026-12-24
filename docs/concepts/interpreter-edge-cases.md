# Interpreter edge-case catalog

This page is generated from the conformance cases. Do not edit it; regenerate it with `python3 scripts/generate_interpreter_catalog.py`.

## Status vocabulary

Every registered language has exactly one status for every case:

- `SUPPORTED` — Minotaur records the result the case describes.
- `PARTIAL` — Minotaur records the result for the subset the reason states.
- `UNSUPPORTED` — Minotaur does not record this, and no planned change targets it. The reason states the conservative boundary.
- `KNOWN_GAP` — Minotaur should record the correct result and does not yet, and a planned change targets this language. The missing facts are listed apart from what is recorded today.
- `NOT_APPLICABLE` — The language has no corresponding operation. The reason says why.

## Case table

| Case | Goal | python | javascript | sql |
| --- | --- | --- | --- | --- |
| [001](#001--repeated-direct-function-declarations) | Repeated direct function declarations | SUPPORTED | SUPPORTED | NOT_APPLICABLE |
| [002](#002--conditional-function-declaration-identity) | Conditional function declaration identity | UNSUPPORTED | UNSUPPORTED | NOT_APPLICABLE |
| [003](#003--divergent-or-omitted-conditional-import-routes) | Divergent or omitted conditional import routes | SUPPORTED | NOT_APPLICABLE | NOT_APPLICABLE |
| [004](#004--direct-function-body-import-source-positions) | Direct function-body import source positions | SUPPORTED | NOT_APPLICABLE | NOT_APPLICABLE |
| [005](#005--agreeing-direct-conditional-import-joins) | Agreeing direct conditional import joins | SUPPORTED | NOT_APPLICABLE | NOT_APPLICABLE |
| [006](#006--eligible-plain-dotted-parent-resolution) | Eligible plain-dotted parent resolution | SUPPORTED | NOT_APPLICABLE | NOT_APPLICABLE |
| [007](#007--same-name-accessor-and-overload-declarations-carry-a-declaration-role) | Same-name accessor and overload declarations carry a declaration role | PARTIAL | PARTIAL | NOT_APPLICABLE |
| [008](#008--naming-identifiers-that-emit-no-reference-facts) | Naming identifiers that emit no reference facts | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [009](#009--anonymous-default-export-bodies-owned-by-the-module) | Anonymous default-export bodies owned by the module | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [010](#010--declaration-and-catch-pattern-defaults-through-the-shared-walker) | Declaration and catch pattern defaults through the shared walker | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [011](#011--unsupported-import-locals-and-new-callees-as-references) | Unsupported import locals and `new` callees as references | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [012](#012--computed-method-keys-without-a-key-text-method-label) | Computed method keys without a key-text method label | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [013](#013--class-field-and-static-field-exclusion-for-both-class-forms) | Class field and static-field exclusion for both class forms | NOT_APPLICABLE | SUPPORTED | NOT_APPLICABLE |
| [014](#014--direct-call) | Direct call | SUPPORTED | SUPPORTED | PARTIAL |
| [015](#015--import-and-call-across-files) | Import and call across files | SUPPORTED | SUPPORTED | SUPPORTED |
| [016](#016--unresolved-reference) | Unresolved reference | SUPPORTED | SUPPORTED | SUPPORTED |
| [017](#017--same-name-definitions) | Same-name definitions | SUPPORTED | SUPPORTED | SUPPORTED |
| [018](#018--inherited-method-through-self) | Inherited method through self | KNOWN_GAP | UNSUPPORTED | NOT_APPLICABLE |
| [019](#019--method-on-a-constructor-assigned-local) | Method on a constructor-assigned local | KNOWN_GAP | UNSUPPORTED | NOT_APPLICABLE |
| [020](#020--module-level-constant-import) | Module-level constant import | KNOWN_GAP | UNSUPPORTED | NOT_APPLICABLE |
| [021](#021--literal-dynamic-import) | Literal dynamic import | KNOWN_GAP | UNSUPPORTED | NOT_APPLICABLE |
| [022](#022--import-inside-a-re-raising-try) | Import inside a re-raising try | KNOWN_GAP | NOT_APPLICABLE | NOT_APPLICABLE |

<!-- fmt:off -->

## Cases

### 001 — Repeated direct function declarations

When a language has repeated direct function declarations, does a later bare use resolve to the last direct binding while preserving lexical shadowing?

#### python — SUPPORTED

`app.py`

```python
def helper():
    return 1


def helper():
    return 2


helper()
```

**Recorded today**

- Symbol `app.helper` of kind `function` at `app.py:1`.
- Symbol `app.helper` of kind `function` at `app.py:5`.
- A `contains` relationship from `app` to `app.helper` (target at `app.py:1`).
- A `contains` relationship from `app` to `app.helper` (target at `app.py:5`).
- A `calls` relationship from `app` to `app.helper` (target at `app.py:5`) at `app.py:9`.

**Must not be recorded**

- A `calls` relationship from `app` to `app.helper` (target at `app.py:1`).

#### javascript — SUPPORTED

`app.js`

```javascript
function target() {}
function target() {}
target();

function shadow(target) {
  return target();
}
```

**Recorded today**

- Symbol `app.target` of kind `function` at `app.js:1`.
- Symbol `app.target` of kind `function` at `app.js:2`.
- A `contains` relationship from `app` to `app.target` (target at `app.js:1`).
- A `contains` relationship from `app` to `app.target` (target at `app.js:2`).
- A `calls` relationship from `app` to `app.target` (target at `app.js:2`) at `app.js:3`.

**Must not be recorded**

- A `calls` relationship from `app` to `app.target` (target at `app.js:1`).
- Any `calls` relationship from `app.shadow`.
- Any `references` relationship from `app.shadow`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding direct function declaration operation.

### 002 — Conditional function declaration identity

When a function declaration is conditional, does the analyzer exclude uncertain declaration identity and keep later use unresolved?

#### python — UNSUPPORTED

Conditional function declarations are excluded from emitted identity, so a later use stays one unresolved reference.

`app.py`

```python
if True:
    def choose():
        return 1
else:
    def choose():
        return 2


def caller():
    return choose()
```

**Recorded today**

- Symbol `app.caller` of kind `function` at `app.py:9`.
- A `references` relationship from `app.caller` to the unresolved reference `choose` at `app.py:10`.

**Must not be recorded**

- Symbol `app.choose` at `app.py:2`.
- Symbol `app.choose` at `app.py:5`.

#### javascript — UNSUPPORTED

Conditional function declarations are excluded from emitted identity, so a later use stays one unresolved reference and records no call.

`app.js`

```javascript
if (flag) {
  function choose() {}
} else {
  function choose() {}
}
function caller() { choose(); }
```

**Recorded today**

- Symbol `app.caller` of kind `function` at `app.js:6`.
- A `references` relationship from `app.caller` to the unresolved reference `choose` at `app.js:6`.

**Must not be recorded**

- Symbol `app.choose` at `app.js:2`.
- Symbol `app.choose` at `app.js:4`.
- Any `calls` relationship from `app.caller`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding conditional function declaration operation.

### 003 — Divergent or omitted conditional import routes

When conditional import arms disagree or an arm omits the import, does the analyzer retain one unresolved focal use instead of a stale edge?

#### python — SUPPORTED

`divergent.py`

```python
def divergent(flag):
    if flag:
        from library import go
    else:
        from other import go
    go()
    value = go
    return value


def replaced_alias(flag):
    if flag:
        import library as lib
    else:
        import other as lib
    lib.go()
```

`library.py`

```python
def go():
    return 1
```

`module_if.py`

```python
ENABLED = True

if ENABLED:
    from library import go


def caller():
    return go()
```

`omitted.py`

```python
def omitted_else(flag):
    if flag:
        from library import go
    go()


def importing_and_terminated(flag):
    if flag:
        from library import go
    else:
        return
    go()
```

`other.py`

```python
def go():
    return 2
```

**Recorded today**

- A `references` relationship from `divergent.divergent` to the unresolved reference `go` at `divergent.py:6`.
- A `references` relationship from `divergent.divergent` to the unresolved reference `go` at `divergent.py:7`.
- A `references` relationship from `divergent.replaced_alias` to the unresolved reference `lib.go` at `divergent.py:16`.
- A `references` relationship from `omitted.omitted_else` to the unresolved reference `go` at `omitted.py:4`.
- A `references` relationship from `omitted.importing_and_terminated` to the unresolved reference `go` at `omitted.py:12`.
- A `imports` relationship from `module_if` to `library.go` at `module_if.py:4`.
- A `references` relationship from `module_if.caller` to the unresolved reference `go` at `module_if.py:8`.

**Must not be recorded**

- Any `calls` relationship from `divergent.divergent`.
- A `references` relationship from `divergent.divergent` to `library.go`.
- A `references` relationship from `divergent.divergent` to `other.go`.
- Any `calls` relationship from `divergent.replaced_alias`.
- A `references` relationship from `divergent.replaced_alias` to `library.go`.
- A `references` relationship from `divergent.replaced_alias` to `other.go`.
- Any `calls` relationship from `omitted.omitted_else`.
- A `references` relationship from `omitted.omitted_else` to `library.go`.
- Any `calls` relationship from `omitted.importing_and_terminated`.
- A `references` relationship from `omitted.importing_and_terminated` to `library.go`.
- Any `calls` relationship from `module_if.caller`.
- A `references` relationship from `module_if.caller` to `library.go`.

#### javascript — NOT_APPLICABLE

JavaScript ESM imports are module-level syntax and have no equivalent conditional binding operation.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding conditional binding operation.

### 004 — Direct function-body import source positions

When a direct named import appears in a function body, do calls and non-call loads after the import resolve at their own source positions?

#### python — SUPPORTED

`app.py`

```python
def caller():
    from library import helper
    helper()
    value = helper
    return value
```

`library.py`

```python
def helper():
    return 1
```

**Recorded today**

- A `imports` relationship from `app` to `library.helper` at `app.py:2`.
- A `calls` relationship from `app.caller` to `library.helper` at `app.py:3`.
- A `references` relationship from `app.caller` to `library.helper` at `app.py:4`.

**Must not be recorded**

- A `calls` relationship from `app.caller` to the unresolved reference `helper`.
- A `references` relationship from `app.caller` to the unresolved reference `helper`.

#### javascript — NOT_APPLICABLE

JavaScript ESM imports are module-level syntax and have no equivalent conditional function-body import operation.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding function-body import operation.

### 005 — Agreeing direct conditional import joins

When every direct `if` arm establishes the same import route, is that route available after the structural join?

#### python — SUPPORTED

`app.py`

```python
def same_named(flag):
    if flag:
        from library import go
    else:
        from library import go
    go()
    value = go
    return value
```

`library.py`

```python
def go():
    return 1
```

**Recorded today**

- A `imports` relationship from `app` to `library.go` at `app.py:3`.
- A `imports` relationship from `app` to `library.go` at `app.py:5`.
- A `calls` relationship from `app.same_named` to `library.go` at `app.py:6`.
- A `references` relationship from `app.same_named` to `library.go` at `app.py:7`.

**Must not be recorded**

- A `calls` relationship from `app.same_named` to the unresolved reference `go`.
- A `references` relationship from `app.same_named` to the unresolved reference `go`.

#### javascript — NOT_APPLICABLE

JavaScript ESM imports are module-level syntax and have no equivalent conditional import join operation.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding conditional import join operation.

### 006 — Eligible plain-dotted parent resolution

Does an eligible plain-dotted import parent resolve a later call or load to the exact declaration without textual-prefix decoys?

#### python — SUPPORTED

`app.py`

```python
import pkg.sub
pkg.sub.child.go()
callback = pkg.sub.child.go
```

`pkg/__init__.py`

```python
```

`pkg/sub/__init__.py`

```python
```

`pkg/sub/child.py`

```python
def go():
    return 1
```

`pkg/sub/sub/child.py`

```python
def go():
    return 2
```

**Recorded today**

- A `imports` relationship from `app` to `pkg.sub` at `app.py:1`.
- A `calls` relationship from `app` to `pkg.sub.child.go` (target at `pkg/sub/child.py:1`) at `app.py:2`.
- A `references` relationship from `app` to `pkg.sub.child.go` (target at `pkg/sub/child.py:1`) at `app.py:3`.

**Must not be recorded**

- A `calls` relationship from `app` to `pkg.sub.sub.child.go`.
- A `references` relationship from `app` to `pkg.sub.sub.child.go`.
- A `calls` relationship from `app` to the unresolved reference `pkg.sub.child.go`.
- A `references` relationship from `app` to the unresolved reference `pkg.sub.child.go`.

#### javascript — NOT_APPLICABLE

JavaScript uses relative named ESM imports rather than Python's plain-dotted parent import operation.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no corresponding plain-dotted import operation.

### 007 — Same-name accessor and overload declarations carry a declaration role

When several definitions legitimately share one qualified name as property accessors or overload declarations, does each emitted declaration carry a declaration role that tells it apart?

#### python — PARTIAL

Recognition is syntactic on the decorator's final name, so an aliased decorator name such as `from typing import overload as ov` with `@ov` records no role.

`app.py`

```python
import builtins
import functools
import typing
import typing as t
import typing_extensions
from typing import overload
from typing import overload as ov


@overload
def parse(value: int) -> int: ...


@typing.overload
def parse(value: str) -> str: ...


@typing_extensions.overload
def parse(value: bytes) -> bytes: ...


def parse(value):
    return value


@overload
async def fetch(value: int) -> int: ...


async def fetch(value):
    return value


@ov
def aliased(value: int) -> int: ...


def aliased(value):
    return value


def mark(cls):
    return cls


@mark
@overload
class Gauge:
    @property
    def level(self):
        return 1

    @level.setter
    def level(self, value):
        pass

    @level.getter
    def level(self):
        return 2

    @level.deleter
    def level(self):
        pass

    @builtins.property
    def spelled(self):
        return 3

    @t.overload
    def convert(self, value: int) -> int: ...

    def convert(self, value):
        return value

    @staticmethod
    @overload
    def build(value: int) -> int: ...

    @staticmethod
    def build(value):
        return value

    @functools.cached_property
    def cached(self):
        return 4

    def plain(self):
        return 5


class Stacked:
    @property
    @overload
    def first(self): ...

    @overload
    @property
    def second(self): ...

    @first.setter
    @property
    def first(self, value): ...

    @overload
    @first.getter
    def first(self): ...
```

**Recorded today**

- Symbol `app.parse` with role `overload` at `app.py:11`.
- Symbol `app.parse` with role `overload` at `app.py:15`.
- Symbol `app.parse` with role `overload` at `app.py:19`.
- Symbol `app.parse` with no role at `app.py:22`.
- Symbol `app.fetch` with role `overload` at `app.py:27`.
- Symbol `app.fetch` with no role at `app.py:30`.
- Symbol `app.aliased` with no role at `app.py:35`.
- Symbol `app.aliased` with no role at `app.py:38`.
- Symbol `app.mark` with no role at `app.py:42`.
- Symbol `app.Gauge` with no role at `app.py:48`.
- Symbol `app.Gauge.level` with role `property` at `app.py:50`.
- Symbol `app.Gauge.level` with role `setter` at `app.py:54`.
- Symbol `app.Gauge.level` with role `getter` at `app.py:58`.
- Symbol `app.Gauge.level` with role `deleter` at `app.py:62`.
- Symbol `app.Gauge.spelled` with role `property` at `app.py:66`.
- Symbol `app.Gauge.convert` with role `overload` at `app.py:70`.
- Symbol `app.Gauge.convert` with no role at `app.py:72`.
- Symbol `app.Gauge.build` with role `overload` at `app.py:77`.
- Symbol `app.Gauge.build` with no role at `app.py:80`.
- Symbol `app.Gauge.cached` with no role at `app.py:84`.
- Symbol `app.Gauge.plain` with no role at `app.py:87`.
- Symbol `app.Stacked` with no role at `app.py:91`.
- Symbol `app.Stacked.first` with role `property` at `app.py:94`.
- Symbol `app.Stacked.second` with role `overload` at `app.py:98`.
- Symbol `app.Stacked.first` with role `setter` at `app.py:102`.
- Symbol `app.Stacked.first` with role `overload` at `app.py:106`.

#### javascript — PARTIAL

`static` is not encoded in the role, so a `static get v` beside an instance `get v` both record role `get`.

`lib.js`

```javascript
export class Gauge {
  constructor() { this._level = 0; }
  get level() { return this._level; }
  set level(value) { this._level = value; }
  static get unit() { return 'm'; }
  reset() { this._level = 0; }
}
const settings = { get size() { return 1; } };
```

`mixed.js`

```javascript
export class Pair {
  static get v() { return 1; }
  get v() { return 2; }
}
```

**Recorded today**

- Symbol `lib.Gauge.constructor` with no role at `lib.js:2`.
- Symbol `lib.Gauge.level` with role `get` at `lib.js:3`.
- Symbol `lib.Gauge.level` with role `set` at `lib.js:4`.
- Symbol `lib.Gauge.unit` with role `get` at `lib.js:5`.
- Symbol `lib.Gauge.reset` with no role at `lib.js:6`.
- Symbol `mixed.Pair.v` with role `get` at `mixed.js:2`.
- Symbol `mixed.Pair.v` with role `get` at `mixed.js:3`.

**Must not be recorded**

- Symbol `lib.size` at `lib.js:8`.
- Symbol `lib.settings.size` at `lib.js:8`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no property accessor or overload declarations that share one qualified name.

### 008 — Naming identifiers that emit no reference facts

When an identifier appears only as a label, a class-expression name, an object-property key, `this`, or a `MetaProperty`, does it stay out of the reference facts?

#### python — NOT_APPLICABLE

Python has no labeled statement, class-expression, `this`, or `MetaProperty` identifier form; the corresponding names are declarations or attribute keys rather than a distinct naming-only syntax.

#### javascript — SUPPORTED

`a.js`

```javascript
function main() {
  const View = class { render() {} };
  outer: for (const item of items) { break outer; }
  const marker = new.target;
}
function render() {}
function outer() {}
function target() {}
```

`good.js`

```javascript
export function good() {}
```

`meta.js`

```javascript
const u = import.meta.url;
```

**Recorded today**

- Symbol `a.main` of kind `function` at `a.js:1`.
- Symbol `a.render` of kind `function` at `a.js:6`.
- Symbol `a.outer` of kind `function` at `a.js:7`.
- Symbol `a.target` of kind `function` at `a.js:8`.
- A `contains` relationship from `meta.js` to `meta`.
- A `contains` relationship from `good.js` to `good`.

**Must not be recorded**

- A `references` relationship from `a.main` to `a.render`.
- A `references` relationship from `a.main` to `a.outer`.
- A `references` relationship from `a.main` to `a.target`.
- A `calls` relationship from `a.main` to `a.render`.
- A `calls` relationship from `a.main` to `a.outer`.
- A `calls` relationship from `a.main` to `a.target`.
- Any `calls` relationship from `meta`.
- Any `references` relationship from `meta`.
- A `references` relationship from `a.main` to the unresolved reference `new`.
- A `references` relationship from `a.main` to the unresolved reference `target`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no labeled statement, class expression, property key, or `MetaProperty` operation.

### 009 — Anonymous default-export bodies owned by the module

When an anonymous default export carries a function body, an arrow body, or a bare expression, are its uses owned by the module symbol without inventing a declaration?

#### python — NOT_APPLICABLE

Python has no default-export operation; a module-level name is always an ordinary declaration.

#### javascript — SUPPORTED

`app.js`

```javascript
import { helper } from './lib.js';
export default function () { helper(); }
export default () => missingInDefault();
export default helper;
```

`lib.js`

```javascript
export function helper() {}
```

**Recorded today**

- A `calls` relationship from `app` to `lib.helper` at `app.js:2`.
- A `references` relationship from `app` to the unresolved reference `missingInDefault` at `app.js:3`.
- A `references` relationship from `app` to `lib.helper` at `app.js:4`.

**Must not be recorded**

- Symbol `app.default` at `app.js:2`.
- Symbol `app.default` at `app.js:3`.
- Symbol `app.default` at `app.js:4`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no module export operation.

### 010 — Declaration and catch pattern defaults through the shared walker

When a declaration, loop-header, or catch pattern carries a default initializer or a computed key, does the shared pattern walker still execute its expressions?

#### python — NOT_APPLICABLE

Python assignment targets have no default-value or computed-key pattern syntax; its analogous parameter defaults are a different operation.

#### javascript — SUPPORTED

`app.js`

```javascript
function topHelper() {}
function nestedHelper() {}
function loopHelper() {}
function catchTarget() {}
function key() {}
const { a = topHelper() } = obj;
function nested() { const { b = nestedHelper() } = obj; }
for (const { c = loopHelper() } of items) {}
try {} catch ({ message = catchTarget() }) {}
const { [key]: v } = obj;
```

**Recorded today**

- A `calls` relationship from `app` to `app.topHelper` at `app.js:6`.
- A `calls` relationship from `app.nested` to `app.nestedHelper` at `app.js:7`.
- A `calls` relationship from `app` to `app.loopHelper` at `app.js:8`.
- A `calls` relationship from `app` to `app.catchTarget` at `app.js:9`.
- A `references` relationship from `app` to `app.key` at `app.js:10`.

**Must not be recorded**

- A `calls` relationship from `app` to `app.nestedHelper`.
- A `calls` relationship from `app.nested` to `app.topHelper`.
- A `references` relationship from `app` to the unresolved reference `v`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no declaration, loop-header, or catch binding-pattern operation.

### 011 — Unsupported import locals and `new` callees as references

When an unsupported import local or a `new` callee is used, does the ordinary lookup record a reference instead of suppressing it or emitting a call?

#### python — NOT_APPLICABLE

Python imports always bind a name, so there is no unsupported-import local, and Python has no `new` callee operation.

#### javascript — SUPPORTED

`app.js`

```javascript
import * as utils from './lib.js';
utils.fmt();
function Widget() {}
new Widget();
new unres();
```

`lib.js`

```javascript
export function fmt() {}
```

**Recorded today**

- A `references` relationship from `app` to the unresolved reference `./lib.js#*` at `app.js:1`.
- A `references` relationship from `app` to the unresolved reference `utils` at `app.js:2`.
- A `references` relationship from `app` to the unresolved reference `utils.fmt` at `app.js:2`.
- A `references` relationship from `app` to `app.Widget` at `app.js:4`.
- A `references` relationship from `app` to the unresolved reference `unres` at `app.js:5`.

**Must not be recorded**

- Any `calls` relationship from `app`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no import local or constructor-call operation.

### 012 — Computed method keys without a key-text method label

When a class method key is computed, does the analyzer walk the key expression without emitting a method symbol named for its identifier text?

#### python — NOT_APPLICABLE

Python class bodies declare methods with fixed `def` names and have no computed method key syntax.

#### javascript — SUPPORTED

`a.js`

```javascript
function pick() {}
function helper() {}
class Box { [pick()]() { helper(); } }
function main() { const Expr = class { [pick()]() { helper(); } }; }
```

**Recorded today**

- Symbol `a.Box` of kind `class` at `a.js:3`.
- A `calls` relationship from `a.Box` to `a.pick` at `a.js:3`.
- A `calls` relationship from `a.Box` to `a.helper` at `a.js:3`.
- A `calls` relationship from `a.main` to `a.pick` at `a.js:4`.
- A `calls` relationship from `a.main` to `a.helper` at `a.js:4`.

**Must not be recorded**

- Symbol `a.Box.pick` at `a.js:3`.
- Symbol `a.Box.<computed>` at `a.js:3`.
- Symbol `a.Expr` at `a.js:4`.
- Symbol `a.main.Expr` at `a.js:4`.
- Symbol `a.Expr.pick` at `a.js:4`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no class or method definition operation.

### 013 — Class field and static-field exclusion for both class forms

Do class field and static-field definitions produce key or initializer facts for either class form?

#### python — NOT_APPLICABLE

Python class fields are annotated assignments or `__init__` attributes and have no class-expression form.

#### javascript — SUPPORTED

`fields.js`

```javascript
function helper() {}
const instance = class { field = helper(); };
const staticView = class { static s = helper(); };
```

`method.js`

```javascript
function helper() {}
const View = class { m() { helper(); } };
```

`pinned.js`

```javascript
function helper() {}
class View { field = helper(); }
```

**Recorded today**

- A `calls` relationship from `method` to `method.helper` at `method.js:2`.

**Must not be recorded**

- Any `calls` relationship from `fields`.
- Any `references` relationship from `fields`.
- Any `calls` relationship from `pinned`.
- Any `references` relationship from `pinned`.
- Any `calls` relationship from `pinned.View`.
- Any `references` relationship from `pinned.View`.
- Any `references` relationship from `method`.
- A `references` relationship from `fields` to the unresolved reference `field`.
- A `references` relationship from `fields` to the unresolved reference `s`.
- A `references` relationship from `pinned` to the unresolved reference `field`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no class or field definition operation.

### 014 — Direct call

Does a call to a routine defined in the same file resolve to that routine?

#### python — SUPPORTED

`app.py`

```python
def helper():
    return 1


def caller():
    return helper()
```

**Recorded today**

- Symbol `app.helper` of kind `function` at `app.py:1`.
- Symbol `app.caller` of kind `function` at `app.py:5`.
- A `calls` relationship from `app.caller` to `app.helper` at `app.py:6`.

#### javascript — SUPPORTED

`app.js`

```javascript
function helper() {
  return 1;
}

function caller() {
  return helper();
}
```

**Recorded today**

- Symbol `app.helper` of kind `function` at `app.js:1`.
- Symbol `app.caller` of kind `function` at `app.js:5`.
- A `calls` relationship from `app.caller` to `app.helper` at `app.js:6`.

#### sql — PARTIAL

A call to a user-defined function in a query resolves; a procedure run with EXEC records no call and is reported as unsupported syntax.

`app.sql`

```sql
CREATE FUNCTION dbo.helper() RETURNS INT AS
BEGIN
    RETURN 1;
END;
GO

CREATE VIEW dbo.caller AS
SELECT dbo.helper() AS value;
GO

CREATE PROCEDURE dbo.task AS
SELECT 1;
GO

CREATE PROCEDURE dbo.runner AS
EXEC dbo.task;
GO
```

**Recorded today**

- Symbol `dbo.helper` of kind `sql:function` at `app.sql:1`.
- Symbol `dbo.caller` of kind `sql:view` at `app.sql:7`.
- Symbol `dbo.task` of kind `sql:procedure` at `app.sql:11`.
- Symbol `dbo.runner` of kind `sql:procedure` at `app.sql:15`.
- A `sql:calls` relationship from `dbo.caller` to `dbo.helper` at `app.sql:8`.

**Must not be recorded**

- Any `sql:calls` relationship from `dbo.runner`.

**Reported diagnostics**

- `unsupported-syntax` at `app.sql:16`.

### 015 — Import and call across files

Does a use of a definition from another file resolve to that definition?

#### python — SUPPORTED

`app.py`

```python
from library import helper


def caller():
    return helper()
```

`library.py`

```python
def helper():
    return 1
```

**Recorded today**

- A `imports` relationship from `app` to `library` at `app.py:1`.
- A `imports` relationship from `app` to `library.helper` at `app.py:1`.
- A `calls` relationship from `app.caller` to `library.helper` at `app.py:5`.

#### javascript — SUPPORTED

`app.js`

```javascript
import { helper } from './lib.js';

export function caller() {
  return helper();
}
```

`lib.js`

```javascript
export function helper() {
  return 1;
}
```

**Recorded today**

- A `imports` relationship from `app` to `lib` at `app.js:1`.
- A `calls` relationship from `app.caller` to `lib.helper` at `app.js:4`.

#### sql — SUPPORTED

`tables.sql`

```sql
CREATE TABLE dbo.orders (id INT);
```

`views.sql`

```sql
CREATE VIEW dbo.recent AS
SELECT id FROM dbo.orders;
```

**Recorded today**

- Symbol `dbo.orders` of kind `sql:table` at `tables.sql:1`.
- Symbol `dbo.recent` of kind `sql:view` at `views.sql:1`.
- A `contains` relationship from `tables.sql` to `dbo.orders`.
- A `contains` relationship from `views.sql` to `dbo.recent`.
- A `sql:reads-from` relationship from `dbo.recent` to `dbo.orders` at `views.sql:2`.

### 016 — Unresolved reference

Does a use of a name that nothing in the analysis defines stay an unresolved reference instead of a guessed target?

#### python — SUPPORTED

`app.py`

```python
def caller():
    return missing()
```

**Recorded today**

- A `references` relationship from `app.caller` to the unresolved reference `missing` at `app.py:2`.

**Must not be recorded**

- Any `calls` relationship from `app.caller`.

#### javascript — SUPPORTED

`app.js`

```javascript
function caller() {
  return missing();
}
```

**Recorded today**

- A `references` relationship from `app.caller` to the unresolved reference `missing` at `app.js:2`.

**Must not be recorded**

- Any `calls` relationship from `app.caller`.

#### sql — SUPPORTED

`app.sql`

```sql
CREATE VIEW dbo.recent AS
SELECT id FROM dbo.missing;
```

**Recorded today**

- A `references` relationship from `dbo.recent` to the unresolved reference `dbo.missing` at `app.sql:2`.

**Must not be recorded**

- Any `sql:reads-from` relationship from `dbo.recent`.

### 017 — Same-name definitions

When two definitions share a name, does each keep its own symbol, and does a use resolve only to a definition the source selects?

#### python — SUPPORTED

`app.py`

```python
from second import helper


def caller():
    return helper()
```

`first.py`

```python
def helper():
    return 1
```

`second.py`

```python
def helper():
    return 2
```

**Recorded today**

- Symbol `first.helper` of kind `function` at `first.py:1`.
- Symbol `second.helper` of kind `function` at `second.py:1`.
- A `imports` relationship from `app` to `second.helper` at `app.py:1`.
- A `calls` relationship from `app.caller` to `second.helper` at `app.py:5`.

**Must not be recorded**

- A `imports` relationship from `app` to `first`.
- A `calls` relationship from `app.caller` to `first.helper`.

#### javascript — SUPPORTED

`app.js`

```javascript
import { helper } from './second.js';

export function caller() {
  return helper();
}
```

`first.js`

```javascript
export function helper() {
  return 1;
}
```

`second.js`

```javascript
export function helper() {
  return 2;
}
```

**Recorded today**

- Symbol `first.helper` of kind `function` at `first.js:1`.
- Symbol `second.helper` of kind `function` at `second.js:1`.
- A `imports` relationship from `app` to `second` at `app.js:1`.
- A `calls` relationship from `app.caller` to `second.helper` at `app.js:4`.

**Must not be recorded**

- A `imports` relationship from `app` to `first`.
- A `calls` relationship from `app.caller` to `first.helper`.

#### sql — SUPPORTED

`first.sql`

```sql
CREATE TABLE dbo.orders (id INT);
```

`second.sql`

```sql
CREATE TABLE dbo.orders (id INT);
```

`views.sql`

```sql
CREATE VIEW dbo.recent AS
SELECT id FROM dbo.orders;
```

**Recorded today**

- Symbol `dbo.orders` of kind `sql:table` at `first.sql:1`.
- Symbol `dbo.orders` of kind `sql:table` at `second.sql:1`.
- A `references` relationship from `dbo.recent` to the unresolved reference `dbo.orders` at `views.sql:2`.

**Must not be recorded**

- Any `sql:reads-from` relationship from `dbo.recent`.

**Reported diagnostics**

- `duplicate-declaration` at `first.sql:1`.
- `duplicate-declaration` at `second.sql:1`.
- `ambiguous-reference` at `views.sql:2`.

### 018 — Inherited method through self

Does a method inherited from a base class resolve when it is called through the instance and when it is passed as a bound method?

#### python — KNOWN_GAP

Methods are not looked up on base classes, so each use through self stays an unresolved reference.

`app.py`

```python
from base import Base


def register(callback):
    return callback


class Child(Base):
    def run(self):
        self.shared()
        return register(self.shared)
```

`base.py`

```python
class Base:
    def shared(self):
        return 1
```

**Recorded today**

- A `references` relationship from `app.Child.run` to the unresolved reference `self.shared` at `app.py:10`.
- A `references` relationship from `app.Child.run` to the unresolved reference `self.shared` at `app.py:11`.
- A `calls` relationship from `app.Child.run` to `app.register` at `app.py:11`.

**Missing today (known gap)**

- A `calls` relationship from `app.Child.run` to `base.Base.shared` at `app.py:10`.
- A `references` relationship from `app.Child.run` to `base.Base.shared` at `app.py:11`.

#### javascript — UNSUPPORTED

A member used through this records nothing, and members are not looked up on base classes.

`app.js`

```javascript
import { Base } from './base.js';

function register(callback) {
  return callback;
}

export class Child extends Base {
  run() {
    this.shared();
    return register(this.shared);
  }
}
```

`base.js`

```javascript
export class Base {
  shared() {
    return 1;
  }
}
```

**Recorded today**

- Symbol `base.Base.shared` of kind `method` at `base.js:2`.
- A `calls` relationship from `app.Child.run` to `app.register` at `app.js:10`.

**Must not be recorded**

- A `calls` relationship from `app.Child.run` to `base.Base.shared`.
- Any `references` relationship from `app.Child.run`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no classes or methods.

### 019 — Method on a constructor-assigned local

Does a method call on a local assigned from a class constructor resolve to that class's method?

#### python — KNOWN_GAP

The local is not known to hold an instance of the class, so the method call records nothing.

`app.py`

```python
from widget import Widget


def build():
    widget = Widget()
    return widget.render()
```

`widget.py`

```python
class Widget:
    def render(self):
        return 1
```

**Recorded today**

- A `calls` relationship from `app.build` to `widget.Widget` at `app.py:5`.

**Missing today (known gap)**

- A `calls` relationship from `app.build` to `widget.Widget.render` at `app.py:6`.

#### javascript — UNSUPPORTED

The local is not known to hold an instance of the class, so the method call records nothing.

`app.js`

```javascript
import { Widget } from './widget.js';

export function build() {
  const widget = new Widget();
  return widget.render();
}
```

`widget.js`

```javascript
export class Widget {
  render() {
    return 1;
  }
}
```

**Recorded today**

- A `references` relationship from `app.build` to `widget.Widget` at `app.js:4`.

**Must not be recorded**

- Any `calls` relationship from `app.build`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no classes, constructors or methods.

### 020 — Module-level constant import

Does an imported module-level constant resolve to its definition?

#### python — KNOWN_GAP

A module-level assignment is not a symbol, so the import of the constant and its use stay unresolved.

`app.py`

```python
from consts import LIMIT


def check(value):
    return value < LIMIT
```

`consts.py`

```python
LIMIT = 10
```

**Recorded today**

- A `imports` relationship from `app` to `consts` at `app.py:1`.
- A `references` relationship from `app` to the unresolved reference `consts.LIMIT` at `app.py:1`.
- A `references` relationship from `app.check` to the unresolved reference `LIMIT` at `app.py:5`.

**Missing today (known gap)**

- Symbol `consts.LIMIT` at `consts.py:1`.
- A `imports` relationship from `app` to `consts.LIMIT` at `app.py:1`.
- A `references` relationship from `app.check` to `consts.LIMIT` at `app.py:5`.

#### javascript — UNSUPPORTED

A top-level const whose value is not a function or arrow expression is not a symbol, so the imported name and its use stay unresolved.

`app.js`

```javascript
import { LIMIT } from './consts.js';

export function check(value) {
  return value < LIMIT;
}
```

`consts.js`

```javascript
export const LIMIT = 10;
```

**Recorded today**

- A `imports` relationship from `app` to `consts` at `app.js:1`.
- A `references` relationship from `app` to the unresolved reference `./consts.js#LIMIT` at `app.js:1`.
- A `references` relationship from `app.check` to the unresolved reference `LIMIT` at `app.js:4`.

**Must not be recorded**

- Symbol `consts.LIMIT` at `consts.js:1`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no module-level constants or imports.

### 021 — Literal dynamic import

Does a dynamic import whose module name is a string literal record an import of that module?

#### python — KNOWN_GAP

importlib.import_module is recorded only as an unresolved reference; the module it names is not linked.

`app.py`

```python
import importlib


def load():
    return importlib.import_module("plugin")
```

`plugin.py`

```python
def run():
    return 1
```

**Recorded today**

- A `references` relationship from `app` to the unresolved reference `importlib` at `app.py:1`.
- A `references` relationship from `app.load` to the unresolved reference `importlib.import_module` at `app.py:5`.

**Missing today (known gap)**

- A `imports` relationship from `app.load` to `plugin` at `app.py:5`.

#### javascript — UNSUPPORTED

A dynamic import() is recorded as an unresolved reference owned by the module, not as an import of the named module.

`app.js`

```javascript
export function load() {
  return import('./plugin.js');
}
```

`plugin.js`

```javascript
export function run() {
  return 1;
}
```

**Recorded today**

- A `references` relationship from `app` to the unresolved reference `./plugin.js#dynamic` at `app.js:2`.

**Must not be recorded**

- Any `imports` relationship from `app`.
- Any `imports` relationship from `app.load`.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no module imports.

### 022 — Import inside a re-raising try

Is a name imported inside a module-level try, whose handlers all re-raise, available to later uses?

#### python — KNOWN_GAP

Imports inside a try suite keep conservative continuation behavior, so the later use stays unresolved even though every handler re-raises.

`app.py`

```python
try:
    from library import helper
except ImportError:
    raise
except OSError:
    raise


def caller():
    return helper()
```

`library.py`

```python
def helper():
    return 1
```

**Recorded today**

- A `imports` relationship from `app` to `library` at `app.py:2`.
- A `imports` relationship from `app` to `library.helper` at `app.py:2`.
- A `references` relationship from `app.caller` to the unresolved reference `helper` at `app.py:10`.

**Missing today (known gap)**

- A `calls` relationship from `app.caller` to `library.helper` at `app.py:10`.

#### javascript — NOT_APPLICABLE

JavaScript ESM imports are module-level declarations and cannot appear inside try.

#### sql — NOT_APPLICABLE

The bounded SQL slice has no module imports.

<!-- fmt:on -->
