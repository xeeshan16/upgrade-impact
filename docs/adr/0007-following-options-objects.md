# ADR 0007: Following options objects to the line that writes them

Status: accepted (maintenance, 2026-12-04)

## Context

ADR 0006 made the webpack-dev-server 4.15.1 -> 5.0.2 bump in mdn/yari read
its migration guide. The next model run (qwen2.5:7b, 6 impact + 6 clean dev
cases, [run 47111234868](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111234868))
turned that case from a wrong "no impact" into "affected", but only through
`devServer.close()` in `client/scripts/start.js`. The claims the guide gave
for the other half of the fix, "the `https` option was removed in favor of
`server`", came back `not_found`.

They could not be found. The project passes webpack-dev-server a name, not
an object literal:

```js
// client/scripts/start.js
import WebpackDevServer from "webpack-dev-server";
import createDevServerConfig from "../config/webpackDevServer.config.js";
const serverConfig = { ...createDevServerConfig(proxyConfig, host), host, port };
const devServer = new WebpackDevServer(serverConfig, compiler);
```

and `https: getHttpsConfig()` is written in
`client/config/webpackDevServer.config.js`, which never imports the package.
The index recorded the call with no keywords at all, so every "option X was
removed" claim said this call does not pass X, and every "option X now
defaults to Y" claim said it relies on the default. Both are wrong for the
same reason.

This is the usual shape of JavaScript configuration: an options object built
in a helper or a config module and handed to the package by name.

## Decision

Resolve call arguments statically (`src/upgrade_impact/index/js_options.py`):

1. **What is followed.** From an argument of a call into the package (or a
   spread inside a literal argument): object literals and their spreads;
   `const`/`let`/`var` bindings and function declarations in the same file;
   calls to local functions that return an object literal; ESM imports and
   `require` of relative modules to their default or named exports
   (`export default`, `export function`, `export const`, `export { a as b }`,
   `module.exports`, `exports.x`). At most 8 hops, with a cycle guard.
2. **What stops it.** Parameters, member expressions, calls into other
   packages, anything computed. A name declared more than once in a file, or
   used as a parameter anywhere in it, is not followed: scoping is not
   modelled, so the tool refuses to guess which binding is meant.
3. **What the call gets.** The followed keys become the call's keywords. A
   spread that resolves completely no longer counts as `**` ("may pass
   anything"); one that does not still does. An argument that resolves to
   nothing (a URL string, a callback, a parameter) adds nothing, exactly as
   before.
4. **Where the key is written.** Each followed key is also recorded as a
   usage of kind `option` at the line that writes it, with the called API as
   its symbol and a `via` that names the call and the hops
   ("option passed to webpack-dev-server at client/scripts/start.js:112
   through serverConfig -> createDevServerConfig()
   (client/config/webpackDevServer.config.js)"). Option usages match
   parameter claims only, by the key they write. They never stand for the
   call: a changed default and a symbol claim are matched against the call,
   and option lines are not candidates for claims that name no API.

## Consequences

- On mdn/yari's snapshot, the claim "`https` was removed in favor of
  `server`" now reaches `https: getHttpsConfig(),` (line 97 of the config
  module), the line the project's fix changed, as a "possible" match the model
  then reviews, alongside the call at line 112.
- Measured on every npm case of the dev split (59 bumps; index only, no
  model, snapshots exported with `git archive`): fixed hunks within two lines
  of a usage went from 13 to 14 of 37 on the 11 impact cases, and the only
  case that changed is the one above. On the 48 clean bumps, two (both
  nestjs/nest sinon bumps) gained one option usage each: `sinon.mock(original)`
  where `original` is the object being mocked, not options. Indexing time
  did not change measurably (30.8 s vs 30.4 s for all 59).
- Like literal arguments before it, a followed object is assumed to be
  options whatever its position, so a payload passed by name
  (`axios.post(url, body)`) contributes keys too. Those only matter to a
  claim that names that exact key, and such matches are "possible" unless
  the claim also names the API.
- Not covered: Python (`Client(**settings)` built elsewhere), objects built
  by mutation (`opts.https = true`), class fields, and configuration that is
  never passed to a call (`devServer` in `webpack.config.js`). The last is
  the ROADMAP's config-files item.
