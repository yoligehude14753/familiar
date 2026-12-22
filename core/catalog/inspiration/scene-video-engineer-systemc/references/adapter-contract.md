# SystemC project interface

The adapter checks a supplied real project directory for C/C++/CMake sources, calls the existing `pkg-config --modversion systemc` interface, resolves the configured `CXX` or `c++`, checks CMake availability, and checks a user-provided golden file. It does not construct a compiler command because no project build entry was provided. It does not compile or simulate. The local probe returned that package `systemc` could not be found.
