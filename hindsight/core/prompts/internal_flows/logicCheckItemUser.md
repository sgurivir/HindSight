Check one data item for disagreement between the functions that write, read and mutate it.

**Data item:** {data_item}
**Functions involved:** {functions}

## FUNCTION CONTRACTS

```json
{contracts}
```

## PRE-CHECK HINTS (unconfirmed)

```json
{hints}
```

Compare what each writer stores against what each reader assumes: nil-ability, valid range, units, format, sentinel values, and the conditions under which each write or read happens. Report a finding only when you find a concrete disagreement.
