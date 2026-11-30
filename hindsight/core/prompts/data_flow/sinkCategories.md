
## SINK CATEGORIES

A "data sink" is any operation where attacker-controlled data reaching it could have security impact.
Classify each function into one of these categories if it is a sink, or "none" if it is not.

### 1. `process_execution`
Spawning processes, executing shell commands, interpreting code at runtime.
Examples across languages:
- Calling system(), exec(), popen(), subprocess, Runtime.exec(), os/exec
- eval(), Function() constructor, exec() (Python), dlopen/dlsym
- Script engine evaluation, template rendering with code execution
- Loading plugins, dynamic libraries, or modules from paths

### 2. `file_system_write`
Writing, creating, deleting, renaming, or modifying files and directories, changing permissions.
Examples:
- open() for writing, fwrite, writeFile, FileOutputStream, os.WriteFile
- unlink/remove/delete file operations
- chmod, chown, setxattr, modifying file metadata
- Creating symlinks or hard links

### 3. `network_output`
Sending data over a network connection — HTTP responses, socket writes, DNS lookups with attacker-controlled hostnames.
Examples:
- send(), sendto(), write() on sockets, URLSession, HttpURLConnection
- HTTP response body/header construction
- WebSocket message sends
- SMTP, DNS, or other protocol output

### 4. `database_write`
Executing queries that modify persistent storage — SQL INSERT/UPDATE/DELETE, NoSQL mutations, key-value store writes.
Examples:
- SQL query execution (especially with string interpolation)
- ORM save/update/delete operations
- Key-value store put/set operations (Redis, LevelDB, NSUserDefaults, SharedPreferences)
- Core Data / Realm / Room saves

### 5. `memory_operation`
Buffer copies, array/pointer indexing, or memory allocation where the size, index, or source is attacker-influenced.
Examples:
- memcpy, memmove, strncpy with attacker-controlled length
- Array indexing with unchecked external index
- malloc/calloc/realloc with attacker-controlled size
- Buffer reads/writes with computed offsets

### 6. `deserialization`
Deserializing complex objects from data that may be attacker-influenced — type confusion, code execution, gadget chains.
Examples:
- NSKeyedUnarchiver, Java ObjectInputStream, pickle.load, JSON.parse into typed objects
- Protocol buffer / flatbuffer parsing from untrusted sources
- YAML/XML parsing with object instantiation (YAML.load, XMLDecoder)
- Custom binary format parsing

### 7. `authentication_authorization`
Making access control decisions — verifying credentials, checking permissions, validating tokens.
Examples:
- Password comparison / hash verification
- Token/JWT validation and claims extraction
- Entitlement/capability checks
- Role/permission gate functions
- Session creation or validation

### 8. `cryptographic_operation`
Cryptographic operations where attacker-controlled input affects key material, plaintext, IV, or algorithm selection.
Examples:
- Key derivation (PBKDF2, scrypt, HKDF) with external input
- Encryption/decryption with attacker-influenced parameters
- Digital signature creation or verification
- HMAC computation, hash generation for security purposes
- Random number generation seeding

### 9. `system_state_modification`
Changing system-wide or process-wide state — setting system time, modifying system configuration, changing locale/timezone.
Examples:
- settimeofday, clock_settime, SetSystemTime
- System configuration writes (registry, plist, sysctl)
- Environment variable modification for child processes
- Kernel parameter changes

### 10. `ipc_output`
Sending data to other processes via inter-process communication mechanisms.
Examples:
- XPC message replies, D-Bus signal emission, Windows named pipes
- Shared memory writes
- Unix domain socket sends
- Android Binder/Intent sends, ContentProvider mutations
- POSIX message queue writes

### 11. `logging_with_user_data`
Logging or diagnostic output where attacker-controlled strings are interpolated — format string vulnerabilities, log injection.
Examples:
- printf/NSLog/syslog with format strings from external data
- Log frameworks where user input flows into log messages without sanitization
- Crash report / analytics payloads containing user-controlled data
- Audit trail writes with unsanitized input

### 12. `dynamic_dispatch`
Method resolution, class loading, or function invocation determined by attacker-controlled strings.
Examples:
- NSSelectorFromString / performSelector with external string
- Class.forName / reflection-based instantiation
- getattr() / importlib with user-controlled module names
- Dynamic method dispatch based on command strings from IPC

### 13. `url_path_construction`
Building URLs, file paths, or resource identifiers by concatenating or interpolating attacker-controlled data.
Examples:
- String concatenation to form file paths (path traversal)
- URL construction with user-controlled components (SSRF)
- Resource identifier building (scheme://host/path from external data)
- Template-based path construction

### 14. `query_construction`
Building query strings for databases, search engines, or directory services from external data.
Examples:
- SQL string concatenation or interpolation (SQL injection)
- LDAP query construction
- XPath/XQuery building
- GraphQL query string assembly
- OS command string building (command injection)
- Regular expression construction from user input (ReDoS)

### 15. `markup_generation`
Generating HTML, XML, JavaScript, or other interpreted markup from external data — XSS, injection.
Examples:
- HTML template rendering with user-controlled variables
- JavaScript code generation / embedding
- XML document construction with external values
- Email body construction with user content

### 16. `privilege_boundary`
Functions that transition between privilege levels — setuid, sandbox escape, entitlement-gated operations.
Examples:
- setuid/setgid/seteuid calls
- Sandbox policy evaluation or escape
- Entitlement verification before privileged operation
- Capability acquisition or dropping
- Switching between security contexts

### 17. `resource_allocation`
Allocating system resources (threads, file descriptors, network connections, semaphores) where the count or size is attacker-influenced — denial of service.
Examples:
- Thread/goroutine/task creation in loops controlled by external input
- File descriptor or socket allocation without bounds
- Semaphore/lock creation with attacker-controlled count
- Timer/alarm registration in unbounded quantities

### 18. `notification_broadcast`
Broadcasting system-wide or cross-process notifications/signals that affect other components.
Examples:
- CFNotificationCenterPostNotification, NSNotificationCenter
- Android broadcast intents
- D-Bus signals, Windows messages
- POSIX signals to other processes (kill/sigqueue)
