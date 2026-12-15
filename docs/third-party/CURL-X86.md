# The Windows x86 curl binding

Market uses curl_cffi 0.17.1. PyPI provides a Windows x64 wheel for this version. The Windows x86 build uses the same upstream source release and links a separate 32-bit binding to the upstream [i686 curl-impersonate 2.4.2 library](https://github.com/lexiforest/curl-impersonate/releases/tag/v2.4.2).

## Build on 64-bit Windows

Start in a clean Market checkout. The compiler runs on an x64 host. The virtual environment, Python headers, import library and output use x86. People running the packaged app do not need the compiler or a Python installation.

~~~powershell
python -I tools/release_env.py --arch x86
.\.venv\Scripts\python.exe -I tools/build_curl_x86.py
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m pip check
~~~

Continue with the [Market build instructions](../../README.md) using this virtual environment. Use a separate checkout for x64.

For an offline binding build, copy all six files listed in [the input lock](../../tools/curl-x86.lock.json) into one folder. Keep each URL's original filename. Add `--cache PATH` to the binding command. A missing or altered file stops the build. The Python setup and remaining Market dependencies have separate download requirements.

## What gets verified

1. The builder checks the byte count and SHA-256 of the source archive, the native library archive, the Zig compiler and the cffi, pycparser and certifi wheels before use.
2. Upstream's CFFI generator emits the binding. Zig 0.14.1 compiles it and the upstream shim for x86 Windows. The binding dynamically loads the original curl DLL.
3. The builder checks both PE machine types, constructs a wheel with fixed metadata and verifies its full SHA-256 before installation. It opens and closes a curl handle locally.
4. Release packaging checks the native files independently against [the x86 manifest](reviewed-x86.json). It includes the curl_cffi MIT notice, the Zig and MinGW-w64 terms from the verified compiler distribution, and the [native library notices](curl-impersonate-NOTICES.txt).

If any hash changes, stop and inspect the exact input versions, target architecture, generated files and terms. Compare clean builds from independent directories before updating the lock and release manifest together. The wheel check covers this dependency only.
