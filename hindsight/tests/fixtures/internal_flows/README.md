# Internal flows fixture repository

Small Objective-C and Swift sources for `--check-data-flows`, used by
`hindsight/tests/analyzers/data_flow/internal_flows/test_fixture_state_access.py`
(Phase 2/3) and by later phases' end-to-end tests. `merged_call_graph.json` is a
hand-written merged call graph in the same shape the AST tools produce
(`file`, `functions[].function` as `Class::method`,
`functions[].context.start/end`, `functions[].functions_invoked`); its line
numbers match the sources exactly.

Each bug is marked `// SEEDED: <category>` at the line that is wrong, with a
`// CONTROL: <category>` nearby showing the same pattern handled correctly.
Category ids match `hindsight/core/knowledge/logic_bug_catalog.py`.

| # | Category | Seeded (wrong) | Control (correct) |
| - | --- | --- | --- |
| 1 | `contract_mismatch` | `Session.swift:18` `logout()` writes `nil` to `authToken`; `Session.swift:23` `sendRequest()` force-unwraps it | `Session.swift:29` `sendRequestSafely()` uses `if let` |
| 2 | `lossy_conversion` | `Session.swift:37` `setDurationFromServer(ms:)` stores milliseconds into `durationSeconds`; `Session.swift:47` `minutesElapsed()` assumes seconds | `Session.swift:43` `setDurationFromServerCorrectly(ms:)` divides by 1000 before storing |
| 3 | `inconsistent_handling` | `Session.swift:54` `setEmailFromImport(_:)` stores the raw value; `Session.swift:64` `matchesStoredEmail(_:)` assumes it was normalized | `Session.swift:60` `setEmailFromSignup(_:)` trims and lowercases first |
| 4 | `asymmetric_round_trip` | `Cart.m:17` `Cart.encodeWithCoder:` encodes under `"cartItems"`; `Cart.m:24` `initWithCoder:` decodes `"items"` | `CartSafe` (`Cart.m:113`/`Cart.m:120`) uses `"items"` on both sides |
| 5 | `lost_data` | `Cart.m:34` `updateProfileName:` returns early after mutating `profileName` in memory, skipping the persist call at `Cart.m:38` | `Cart.m:42` `updateProfileNameSafely:` persists before the early return |
| 6 | `stale_state` | `Cart.m:53` `addItemWithoutUpdatingTotal:` mutates `items` but never updates the cached `total` | `Cart.m:58` `addItemAndUpdateTotal:` updates `total` in the same method |
| 7 | `concurrency` | `Session.swift:72`-`73` `refreshStatusInBackground()` writes `statusText`/`statusLabel.text` from `DispatchQueue.global()` | `Session.swift:79` `refreshStatusInBackgroundSafely()` hops to `DispatchQueue.main` first |
| 8 | `boundaries` | `Cart.m:66` `lastItemPrice` indexes `items[items.count]`, one past the end (and crashes when `items` is empty) | `Cart.m:77` `lastItemPriceSafe` guards the empty case and reads `items.count - 1` |

`ordering` and `contract_mismatch`'s sibling categories are not separately
seeded here; `contract_mismatch` covers both the nil bug (#1) and, by the
catalog's own description ("nil, range, units, format, sentinel"), could also
cover #2 — #2 is labeled `lossy_conversion` instead so the fixture exercises
more of the catalog's vocabulary.

## Other state accessed by the fixture (not a seeded bug)

Exercised so Phase 2/3 extraction is tested against every item type the
catalog cares about:

- Persisted key (`defaults:`) with a key constant: `Session.swift:7`
  (`static let sessionTokenKey`) used by `persistToken(_:)` / `loadToken()`
  (`Session.swift:90`/`96`), and `Cart.m:3` (`kCartTotalKey`) used by
  `saveTotal` / `loadTotal` (`Cart.m:83`/`87`).
- Notification post/observe: `Session.swift:99`/`103`
  (`"SessionDidExpire"`) and `Cart.m:91`/`95` (`kCartDidUpdateNotification`,
  a `#define`-free `NSString *const`).
- NSCoding key match: `CartSafe` (`Cart.m:113`-`123`).
