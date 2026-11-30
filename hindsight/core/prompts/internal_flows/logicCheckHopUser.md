Check one hop between two functions: a call edge or a write-then-read edge.

**Functions:** {functions}
**Data items touched:** {data_items}

The first function listed is the producer (the caller, or the writer of the data item). The second function listed is the consumer (the callee, or the reader of the data item).

## FUNCTION CONTRACTS

```json
{contracts}
```

## PRE-CHECK HINTS (unconfirmed)

```json
{hints}
```

Compare what the producer guarantees against what the consumer assumes: nil-ability, valid range, units, format, error behavior, threading. Report a finding only when you find a concrete disagreement between the two functions.
