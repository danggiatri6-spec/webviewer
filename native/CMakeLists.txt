add_library(webviewer_core STATIC
  src/json.cpp
  src/heightmap.cpp
  src/ws.cpp
  src/scene.cpp
  src/player_world.cpp
  src/interactions.cpp
  src/module_manager.cpp
  src/host.cpp
  third_party/inrealm/local_scene_pack.cpp
  third_party/inrealm/visibility_policy.cpp
)

target_include_directories(webviewer_core PUBLIC
  ${CMAKE_CURRENT_SOURCE_DIR}/include
  ${CMAKE_CURRENT_SOURCE_DIR}/third_party/inrealm
)
target_link_libraries(webviewer_core PUBLIC ZLIB::ZLIB)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(webviewer_core PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_executable(webviewer-host src/main.cpp)
target_link_libraries(webviewer-host PRIVATE webviewer_core)
set_target_properties(webviewer-host PROPERTIES OUTPUT_NAME "webviewer-host")

if(WEBVIEWER_BUILD_TESTS)
  add_executable(webviewer_tests tests/test_main.cpp)
  target_link_libraries(webviewer_tests PRIVATE webviewer_core)
  target_compile_definitions(webviewer_tests PRIVATE WEBVIEWER_SOURCE_DIR="${CMAKE_SOURCE_DIR}")
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(webviewer_tests PRIVATE -Wall -Wextra)
  endif()
  add_test(NAME webviewer_tests COMMAND webviewer_tests)

  # Python sidecar unit tests (extensions/_sdk + inventory/social/media/marketplace).
  # Optional: only registered when a Python 3 interpreter is available.
  find_package(Python3 COMPONENTS Interpreter QUIET)
  if(Python3_Interpreter_FOUND)
    add_test(NAME extensions_unit COMMAND ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/run_extension_tests.py)
  endif()
endif()