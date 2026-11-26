cmake_minimum_required(VERSION 3.16)
project(SwiftTrackEngine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

find_package(Threads REQUIRED)

add_executable(engine
    main.cpp
    KVStore.cpp
)

target_compile_options(engine PRIVATE -O3 -Wall -Wextra)
target_link_libraries(engine PRIVATE Threads::Threads)
set_target_properties(engine PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
)
