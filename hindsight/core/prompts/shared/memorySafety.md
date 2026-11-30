### Memory safety assumptions

Assume that the code runs in a memory-safe environment:

- All runtime values are valid. All input is sanitized.
- All pointers and references are valid and not null.
- All memory allocations succeed and are large enough.
- All array accesses and buffer operations are in bounds.

Do not report, and do not mention, these types of issue:

- Out-of-bounds access, array index errors, buffer overflow, or buffer underflow. Exception: report a bounds issue if the code shows a clear, explicit off-by-one error. Do not report a general concern such as "could exceed" or "might overflow".
- Null or nil dereference, a missing null check of any type, or an optional-unwrap problem.
- Uninitialized variables, use-after-free, or dangling pointers.
- Memory allocation failure.
- Integer overflow or underflow in an array index.
- An unsafe cast that can fail on a null or incorrect type.
- An issue that occurs only when input data is null, empty, incorrect, or malformed.
- Any other memory-safety concern.

These are not issues in this analysis, because they occur only with data that the assumptions above exclude.
