# Third-party: InRealm local scene modules

Files in this directory are **not** written in this repository. They are copied unchanged
(except for same-directory `#include` paths) from the InRealm mainline viewer:

- Upstream repository: `https://github.com/danggiatri6-spec/sl-hybrid-viewer`
- Branch / commit: `feat/inrealm-dualmode-outfit-stream` at `aa689188a9`
- Original paths in the upstream tree: `hybridworld/inrealm_mode/inrealm_local_scene_pack.{h,cpp}`
  and `hybridworld/inrealm_mode/inrealm_visibility_policy.{h,cpp}`
  (namespaces `hybridworld::inrealm::local_pack` and `hybridworld::inrealm::visibility`).

| File here | Upstream file | Purpose |
| --- | --- | --- |
| `local_scene_pack.h` / `local_scene_pack.cpp` | `inrealm_local_scene_pack.h/.cpp` | `.inrealm` scene pack format: strict JSON manifest validation (format versions 1 and 2), ZIP archive read/write with path rules, install/list/find/remove in a local scene library |
| `visibility_policy.h` / `visibility_policy.cpp` | `inrealm_visibility_policy.h/.cpp` | Unified layer/footprint visibility policy shared between the native Player mode and this host |

Dependencies: C++17 standard library and zlib only. No viewer, LLSD, Boost or network code.

## License

The upstream `sl-hybrid-viewer` repository is a derivative of the Second Life viewer and carries
the **GNU Lesser General Public License v2.1** (`LICENSE` in the upstream tree). These files are
distributed under the same terms as their upstream. See `../../../THIRD_PARTY_NOTICES.md`.

## Syncing with upstream

Copy the four files again from the upstream branch above, rewrite `#include "inrealm_local_scene_pack.h"`
→ `#include "local_scene_pack.h"` and the equivalent for the visibility header, then run
`ctest --test-dir build` — the native tests in `native/tests/test_main.cpp` cover the manifest
validator, corrupt archive rejection and polygon/visibility behaviour used by this host.