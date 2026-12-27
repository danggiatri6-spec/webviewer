cmake_minimum_required(VERSION 3.16)
project(webviewer LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE RelWithDebInfo)
endif()

option(WEBVIEWER_BUILD_TESTS "Build webviewer native tests" ON)

include(GNUInstallDirs)
find_package(ZLIB REQUIRED)

if(WEBVIEWER_BUILD_TESTS)
  enable_testing()
endif()

add_subdirectory(native)