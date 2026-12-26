# Changelog

## 0.1.0 (2026-12-26)


### Features

* **api:** add app factory with settings, json logs, otel and problem errors (WP-003) ([8e205ad](https://github.com/Bastianciito/myjcard-api/commit/8e205ad4aa0899d2f313fa6b6fdb4b16bdaf82b5))
* **api:** commit the openapi contract and fail on drift (WP-010) ([97c6068](https://github.com/Bastianciito/myjcard-api/commit/97c606808ff4991a99131e392889cdc6728a3306))
* **api:** commit the openapi contract and fail on drift (WP-010) ([37a04e3](https://github.com/Bastianciito/myjcard-api/commit/37a04e3d973986f2dbca391cf6e85ebcd4ef92c7))
* **auth:** add the rules of passwords, attempts, sessions and networks (WP-008) ([ea380c6](https://github.com/Bastianciito/myjcard-api/commit/ea380c6cf82b7abb406c5bd509e3e708c79b45e3))
* **auth:** log in, log out and manage the only user (WP-008 part B) ([1941eb8](https://github.com/Bastianciito/myjcard-api/commit/1941eb87f10d637ad5623c2bd33e1069868d049c))
* **auth:** log in, log out and secure every route (WP-008) ([760aa46](https://github.com/Bastianciito/myjcard-api/commit/760aa4627836727894ee0c431d889baf89dfcec6))
* **auth:** prepare the API for the login (WP-008 part A) ([933b8c6](https://github.com/Bastianciito/myjcard-api/commit/933b8c6e9e36562300aca8754522f7f41f5b9c1b))
* **auth:** publish the contract of login, logout and current user (WP-008) ([a50a4ba](https://github.com/Bastianciito/myjcard-api/commit/a50a4ba79bad00a3ba51913aa8b32e5727971f13))
* **auth:** store sessions and check passwords off the event loop (WP-008) ([fd19fb8](https://github.com/Bastianciito/myjcard-api/commit/fd19fb862071dd866979d17bd561a7475c9117ec))
* **data:** add decks, note types, notes, cards and review logs (WP-101) ([1509613](https://github.com/Bastianciito/myjcard-api/commit/1509613835748d6c7afc3b4ea9e9eb3e8f384f2a))
* **db:** add async alembic scaffolding with empty baseline and stairway tests (WP-003) ([d271cdd](https://github.com/Bastianciito/myjcard-api/commit/d271cdd0a851dffc8e37b0887318061e1109570a))
* **db:** add the core data model (WP-101) ([105270b](https://github.com/Bastianciito/myjcard-api/commit/105270bf0b07effb97139cd3a6a813111a98e407))
* **db:** add the session dependency and roll back every integration test (WP-008) ([cfb697d](https://github.com/Bastianciito/myjcard-api/commit/cfb697d913ecca0d0a76dcbb41827bdfe09579f4))
* **db:** add users, sessions and audit_log (WP-008) ([23df419](https://github.com/Bastianciito/myjcard-api/commit/23df419a4b9c7f14dcb77cf3e5b2453b3b41c131))
* **decks:** add the API of decks, presets and note types (WP-106) ([0428dd7](https://github.com/Bastianciito/myjcard-api/commit/0428dd76f4a2d3a10911f0e201f8ca99053a3905))
* **decks:** add the decks, presets and note types API (WP-106) ([631401c](https://github.com/Bastianciito/myjcard-api/commit/631401c474225ac77b580b2fd4950b85cc6b9813))
* **decks:** apply the approved rules of counters, limits and If-Match (WP-106) ([49fc261](https://github.com/Bastianciito/myjcard-api/commit/49fc261a0d409d0c52e6aa9134be76d115fc13bf))
* **decks:** seed local data and prove the limits of decks, presets and note types (WP-106) ([591da5d](https://github.com/Bastianciito/myjcard-api/commit/591da5d35f00ff60a3f1d25a654d743ee410b3b5))
* **domain:** generate cards from templates as safe HTML (WP-102) ([2ab56ce](https://github.com/Bastianciito/myjcard-api/commit/2ab56ce100b441bcf040d25f659e001483469199))
* harden log redaction and telemetry (WP-006) ([0a512fc](https://github.com/Bastianciito/myjcard-api/commit/0a512fcbaedcc350f9af2bc80bab4f30c12756d8))
* **jobs:** add create-user, set-password and purge-sessions (WP-008) ([ba8744f](https://github.com/Bastianciito/myjcard-api/commit/ba8744f0cc93d6a0d85ffbc30d5f90274d32d819))
* **logging:** bind the principal of a request through one path (WP-008) ([be5c3a3](https://github.com/Bastianciito/myjcard-api/commit/be5c3a3bad4ae69425a8043f76cff047f10f7f68))
* **observability:** keep the container healthcheck probe out of logs and traces (WP-006) ([dab3df3](https://github.com/Bastianciito/myjcard-api/commit/dab3df38336425487bd4d513b4eefd3b567d9c37))
* **queue:** build the study queue within the limits of every deck (WP-105) ([1891ffd](https://github.com/Bastianciito/myjcard-api/commit/1891ffda5d87a6ac5a0b68213cdad6191870ba22))
* **queue:** find the logical day of a moment in the user's zone (WP-105) ([15f1829](https://github.com/Bastianciito/myjcard-api/commit/15f18296b2dc6b1619be29b1598dc2ffc124280f))
* **queue:** show learning cards that are not due yet last (WP-105) ([d883301](https://github.com/Bastianciito/myjcard-api/commit/d8833012ddff39c75adb58a91ec646d2d234711d))
* **queue:** study queue and logical day (WP-105) ([26184da](https://github.com/Bastianciito/myjcard-api/commit/26184daf512d0cd35e5312eb4aebbaf66e4dc607))
* **scheduling:** add the scheduler protocol and the fsrs adapter (WP-103) ([5194d96](https://github.com/Bastianciito/myjcard-api/commit/5194d96a0241356eddadd430cf383923ac2016fb))
* **scheduling:** add the scheduler protocol and the fsrs adapter (WP-103) ([bb65552](https://github.com/Bastianciito/myjcard-api/commit/bb65552f9987185cd33199d3607d0b0f29d20291))
* **telemetry:** opt in to stable http semantic conventions (WP-006) ([e59c0c0](https://github.com/Bastianciito/myjcard-api/commit/e59c0c010c12535854015dddcfcf17d491a0fbf8))
* **templates:** render cards and cloze with a last-step sanitizer (WP-102) ([415ac0f](https://github.com/Bastianciito/myjcard-api/commit/415ac0fdfc8b366421a34dafc260e2144bd47f65))
* **templates:** render cards from escaped text without user html (WP-102) ([49b0ab0](https://github.com/Bastianciito/myjcard-api/commit/49b0ab08d5ab44640cadf6c997010502cc39d4fd))
* **templates:** show a mark as typed after a backslash (WP-102) ([34d7daa](https://github.com/Bastianciito/myjcard-api/commit/34d7daabb5f76d7671384b559350e12df853f322))


### Bug Fixes

* **api:** blame the body only when it cannot be read, and check every route (WP-008) ([48a879e](https://github.com/Bastianciito/myjcard-api/commit/48a879e5e0a5e129389d338d98cae34f16cbfc77))
* **api:** declare every error of the contract as a problem (WP-010) ([2ef2b70](https://github.com/Bastianciito/myjcard-api/commit/2ef2b70579f6b8a23cf8a4e3257f73f0e2c72569))
* **api:** handle structured http errors and shut down each resource independently (WP-003) ([a0025ae](https://github.com/Bastianciito/myjcard-api/commit/a0025ae57aa70800d04e8a0dfb1f425ce06cd9e4))
* **api:** never log a part of a long name from the client (WP-008) ([5f562e7](https://github.com/Bastianciito/myjcard-api/commit/5f562e7301b3c54f2346d8000b899099c815e465))
* **api:** stop waiting for a lock after five seconds (WP-106) ([b659dd8](https://github.com/Bastianciito/myjcard-api/commit/b659dd804df4eeaae398a4653d354a6a6ac0c08f))
* **auth:** keep logins during a renewal, steady waits and strict hashes (WP-008) ([85cbbb4](https://github.com/Bastianciito/myjcard-api/commit/85cbbb4cc952d5983caed5b3ad5ee5bfde91ac10))
* **ci:** let dependabot move the shared hook and workflows on their own (WP-007) ([0dec3e1](https://github.com/Bastianciito/myjcard-api/commit/0dec3e12872ef1899319c8127b2c7b09bf85987d))
* **ci:** read the whole container log before checking it (WP-007) ([4db1c79](https://github.com/Bastianciito/myjcard-api/commit/4db1c79cb545706619a42ddcf6fb44098701add9))
* **config:** refuse an origin that no browser sends (WP-008) ([6cf9446](https://github.com/Bastianciito/myjcard-api/commit/6cf944665e9711fe5cd50859cfdfba3d7ee341c5))
* **data:** show Inversa on no back of the starting note type (WP-101) ([6276572](https://github.com/Bastianciito/myjcard-api/commit/6276572e7c78b2d4cb0ec9a8e6523213084620e7))
* **db:** log offline migrations to stderr and online migrations to stdout (WP-003) ([5ef8b17](https://github.com/Bastianciito/myjcard-api/commit/5ef8b1779f85f3b5a321141c5144ae792708cdd0))
* **db:** send alembic logs to stderr so offline sql stays pure (WP-003) ([caf4c60](https://github.com/Bastianciito/myjcard-api/commit/caf4c605d06120febba11bdffc8bf2f9a677f448))
* **decks:** finish a seed that stopped half way on the next run (WP-106) ([9abde01](https://github.com/Bastianciito/myjcard-api/commit/9abde01f1fc32e6e9da32a1045464fb96dc40afb))
* **decks:** move and rename a deck at once and give new parts UUIDv7 (WP-106) ([f69ff4c](https://github.com/Bastianciito/myjcard-api/commit/f69ff4c9156c03c475cbcf93018ccd044857ae79))
* **image:** fail the image check without time zone data (WP-008) ([c42700b](https://github.com/Bastianciito/myjcard-api/commit/c42700b7c343c31e9c522675a2ea6be7bfbe3022))
* **image:** stop within five seconds with unfinished requests (WP-008) ([f42d08f](https://github.com/Bastianciito/myjcard-api/commit/f42d08f67eff3ae7b6852ee44f0e3d6114e0b584))
* **logging:** align sensitive names with the web redactor (WP-006) ([b5a975f](https://github.com/Bastianciito/myjcard-api/commit/b5a975f39d9843c712e8430ffea0499941f7ab6a))
* **logging:** close the ways around the masked log before the login (WP-008) ([0947f7d](https://github.com/Bastianciito/myjcard-api/commit/0947f7d3083e633df45f3367848e61bd6368b6b0))
* **logging:** do not mark a span as failed for a handled database error (WP-008) ([d2113fa](https://github.com/Bastianciito/myjcard-api/commit/d2113faa8b7cd8066805ea44333131f0f5fcce86))
* **logging:** find the real closing quote of a secret in linear time (WP-008) ([716eba6](https://github.com/Bastianciito/myjcard-api/commit/716eba636f51d51bdf5691a696c9dd7e6bf20e86))
* **logging:** hide every error around a database or validation error (WP-008) ([90c9551](https://github.com/Bastianciito/myjcard-api/commit/90c9551f8ba854086f6e02023e96b00870be19cc))
* **logging:** keep only class, SQLSTATE and constraint of a database error (WP-008) ([a50dffe](https://github.com/Bastianciito/myjcard-api/commit/a50dffeef3e2cf3ca91355942e8c003e7ac7a3b4))
* **logging:** limit the logged locations and check request parts in log calls (WP-008) ([0b6ff92](https://github.com/Bastianciito/myjcard-api/commit/0b6ff92453503d9ca6c3aa65294e2bb0a65b7596))
* **logging:** mask multi-line values, value tails and split names (WP-006) ([efc2826](https://github.com/Bastianciito/myjcard-api/commit/efc28266985e99007245481d04cf8a9bf85c12fb))
* **logging:** mask raw header pairs and check that no log call gets headers (WP-008) ([684955a](https://github.com/Bastianciito/myjcard-api/commit/684955a4b64b7eca2d28033d784286ed44dac749))
* **logging:** mask secrets in linear time on capped input and in more forms (WP-003) ([287a908](https://github.com/Bastianciito/myjcard-api/commit/287a908e7f12a02574b66688ecb778051e832e7b))
* **logging:** mask unclosed, escaped, bracketed and camelCase secrets linearly (WP-006) ([780dffc](https://github.com/Bastianciito/myjcard-api/commit/780dffc20cb52f1915c36d99e509014864659d9e))
* **logging:** name the error chain, its place and the trace when a line cannot be rendered (WP-008) ([41edeaa](https://github.com/Bastianciito/myjcard-api/commit/41edeaaf714cb6c938a2c0ff65af12296ce6d8ab))
* **logging:** never lose or print a log record that cannot be rendered (WP-008) ([68f8a56](https://github.com/Bastianciito/myjcard-api/commit/68f8a568e33287a3a1d545a444d8311fdf85d1e5))
* **logging:** replace a library message about a database error (WP-008) ([47ae07a](https://github.com/Bastianciito/myjcard-api/commit/47ae07ae3ee88cf17db4e1b3ad48508e02931047))
* **logging:** scrub every value type and more credential forms (WP-003) ([0c37bce](https://github.com/Bastianciito/myjcard-api/commit/0c37bceda07a0f25eddf894fb3ee5a8783e7707c))
* **observability:** keep postgres row details out of logs and spans (WP-006) ([c2bd640](https://github.com/Bastianciito/myjcard-api/commit/c2bd6404161d7475baa09cae910dee20850cad63))
* **openapi:** refuse a model with the name of an error model (WP-008) ([274ae5d](https://github.com/Bastianciito/myjcard-api/commit/274ae5dfa05b36418163865e4ac55238188af8f9))
* **telemetry:** cut every exporter even if one cannot stop (WP-008) ([3e66946](https://github.com/Bastianciito/myjcard-api/commit/3e66946f8a255a766ce854af863ec070a97ec5aa))
* **telemetry:** stop within three seconds without a collector (WP-008 part F) ([5a8ffa2](https://github.com/Bastianciito/myjcard-api/commit/5a8ffa28fb4a2b6b61acc8bafe739ea67c8027bd))
* **telemetry:** stop within three seconds without a collector (WP-008) ([3dedab0](https://github.com/Bastianciito/myjcard-api/commit/3dedab00be352ac8b842a1ac58c3c853f33f4dbd))
* **telemetry:** strip query and userinfo from span urls and isolate shutdown steps (WP-003) ([0442300](https://github.com/Bastianciito/myjcard-api/commit/0442300ce91190e22d58bc97ed80cff4f7153d8f))


### Performance Improvements

* **templates:** share the parsed fields between the cards of a note (WP-102) ([d12355e](https://github.com/Bastianciito/myjcard-api/commit/d12355eb2779993f59dabfc91a49189735837bf4))


### Code Refactoring

* **logging:** drop a limit that never applied (WP-008) ([6ae89c5](https://github.com/Bastianciito/myjcard-api/commit/6ae89c567e77629ce34396641e51b1bfc69d9eb0))


### Build System

* add just recipes and a read-only non-root docker image (WP-003) ([03fff22](https://github.com/Bastianciito/myjcard-api/commit/03fff2202c43c16a36cb1f948740ca72a532d36a))
* add justfile with hooks and check recipes (WP-001) ([5ba8b3c](https://github.com/Bastianciito/myjcard-api/commit/5ba8b3cbe2388dbbd2a4994641c806e70fdbe38f))
* add pre-commit hooks for gitleaks and conventional commits (WP-001) ([d9ebad2](https://github.com/Bastianciito/myjcard-api/commit/d9ebad20c61875a29ec12b0963381a1635ea0d9f))
* add uv project pinned to python 3.13 with a 7-day locked tree (WP-003) ([2b8ea6e](https://github.com/Bastianciito/myjcard-api/commit/2b8ea6e97fd3009a3b8ade95cbd9a3a45a9fd276))
* build with uv's own uv_build 0.11 backend and require uv 0.11 (WP-003) ([507f511](https://github.com/Bastianciito/myjcard-api/commit/507f511b8ff4cba2a1bdf977c038253a20e600e8))
* **deps:** add fsrs and hypothesis (WP-103) ([2a12d97](https://github.com/Bastianciito/myjcard-api/commit/2a12d971f69293d6a272bad357905efcef5e1658))
* **deps:** pin hypothesis to its last pure python version (WP-103) ([59a8165](https://github.com/Bastianciito/myjcard-api/commit/59a816559ff2d21cf281d097aad2cfece312aaee))
* **image:** drop apt, dpkg and su, patch debian packages and check capabilities (WP-007) ([beb114b](https://github.com/Bastianciito/myjcard-api/commit/beb114b9ce45a9ee4b4949737e18be3bdd355a7e))
* **image:** drop pip and setuid and setgid bits from the runtime image (WP-007) ([5a39a7e](https://github.com/Bastianciito/myjcard-api/commit/5a39a7e065d1b98b17ceb5c57857cb856b588ff7))
* **image:** take uv from docker hub and prove the capability scan on each run (WP-007) ([541e0e5](https://github.com/Bastianciito/myjcard-api/commit/541e0e575a6a038b7e8cf4dfdebb96fdf4a14569))
* pin pre-commit hook revs to commit shas (WP-001) ([36b0d54](https://github.com/Bastianciito/myjcard-api/commit/36b0d54b7cd321dca908682556ccadfc33cb136c))
* share one tool guard across justfile recipes (WP-001) ([978eba3](https://github.com/Bastianciito/myjcard-api/commit/978eba3278a4cbaef3036f724f6bc18f501ab3ed))
