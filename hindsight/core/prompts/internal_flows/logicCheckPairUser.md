Check one paired operation for a mismatch between its two sides.

**Pair kind:** {pair_kind}
**Owning class:** {owning_class}
**First side:** {first_functions}
**Second side:** {second_functions}
**Data items:** {data_items}

The two sides must mirror each other. For example, every key `encode(with:)` writes must be a key `init(coder:)` reads; every `addObserver` call must have a matching `removeObserver` call; every `save` must have a matching `load`.

## FUNCTION CONTRACTS

```json
{contracts}
```

## PRE-CHECK HINTS (unconfirmed)

```json
{hints}
```

Check whether the two sides actually mirror each other. Look for a missing partner, a key or field present on one side only, a different format or unit on each side, or a condition under which one side runs but the other does not. Report a finding only when you find a concrete mismatch.
