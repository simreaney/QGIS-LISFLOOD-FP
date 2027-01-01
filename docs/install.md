# Install

![The build tool in the Processing Toolbox](images/build-tool.png)

The plugin does not include LISFLOOD-FP. You download its source code, and the plugin
builds it for you.

You need:

- **QGIS** 3.28 or later. QGIS 4 works too.
- The **LISFLOOD-FP source code**, version 8.2, from [Zenodo](https://zenodo.org/records/13121102).
- A **C++ compiler** and **CMake**.

## 1. Install the plugin

Either:

- open **Plugins ▸ Manage and Install Plugins**, and search for *QGIS-LISFLOOD-FP*; or
- download this repository as a zip, and use **Install from ZIP** in the same window.

The first gives you the latest release. The second gives you the newest changes too.

## 2. Get the source code

Download the zip from [Zenodo](https://zenodo.org/records/13121102) and unzip it.
Keep the folder that holds `CMakeLists.txt`. You will point the plugin at it.

## 3. Install the build tools

### macOS

Apple's own compiler lacks **OpenMP**, which LISFLOOD-FP needs. Use the one from
[Homebrew](https://brew.sh):

```bash
brew install cmake llvm libomp
```

LISFLOOD-FP also asks for **libnuma**, which exists only on Linux. The plugin gives CMake
a stand-in for it. Your copy of the source code stays as it was.

### Linux

On Debian and Ubuntu:

```bash
sudo apt install cmake g++ libnuma-dev
```

Without `libnuma-dev`, CMake stops and says it cannot find NUMA.

### Windows

Install [CMake](https://cmake.org/download/), and
[Visual Studio](https://visualstudio.microsoft.com/) with *Desktop development with C++*.
These two steps are untested. Please
[open an issue](https://github.com/simreaney/QGIS-LISFLOOD-FP/issues) if they need changing.

## 4. Build it

1. Open the **Processing Toolbox**.
2. Run **LISFLOOD-FP ▸ Setup ▸ Build or locate LISFLOOD-FP executable**.
3. Choose the source folder from step 2.
4. Press **Run**.

The plugin configures, compiles, checks the result, and remembers it. The executable goes
in `~/.lisflood-fp/build`. The top of the panel then names the version it will use.

> **8.2 says it is 8.1.0.** The source on Zenodo is release 8.2, but the program it builds
> reports itself as 8.1.0. You have the right one.

**NetCDF** is off by default. Turn it on in the advanced settings if you need the model's
`netcdf_out` or `dynamicrainfile` keywords.

## Build by hand

The plugin runs these two commands. On macOS it adds the stand-in for libnuma and the
Homebrew compiler.

```bash
cmake -S <source> -B ~/.lisflood-fp/build -DCMAKE_BUILD_TYPE=Release -D_CONFIG=<plugin>/config.qgis.cmake
cmake --build ~/.lisflood-fp/build --target lisflood --config Release -j
```

## Where it has been tested

| System | QGIS | LISFLOOD-FP |
|---|---|---|
| macOS 26, Apple Silicon | 3.42 (Qt 5) and 4.0.1 (Qt 6) | 8.1.0 |
| Ubuntu 24.04, x86-64 | 4.4.1 (Qt 6) | 8.2 source, reporting 8.1.0 |

Next: [your first model](first-model.md).
