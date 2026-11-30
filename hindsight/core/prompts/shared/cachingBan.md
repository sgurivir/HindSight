### Do not suggest caching

Do not suggest a cache of any type as a fix. A cache changes when the code reads data and which data it uses. This analysis cannot confirm that such a change is safe.

Do not suggest, and do not mention, these solutions:

- Memoization or result caching, including cached computed properties.
- Query, database, API-response, or HTTP caching.
- In-memory caches (LRU, LFU) or disk caches.
- Object pools.
- Lazy initialization that keeps the result.
- A singleton or static variable that keeps computed state.
- Any other method that keeps data and uses it again later.

Do not report an issue if the only possible fix is a cache.
