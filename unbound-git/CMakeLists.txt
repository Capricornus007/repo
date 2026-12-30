cmake_minimum_required(VERSION 3.20)
project(dnstap_tools LANGUAGES C CXX)

# 只建置主機工具。兩個執行檔共用同一套靜態 C++ 函式庫，不安裝到系統。
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
set(BUILD_SHARED_LIBS OFF)
set(protobuf_INSTALL OFF)
set(protobuf_BUILD_TESTS OFF)
set(protobuf_LOCAL_DEPENDENCIES_ONLY ON)
add_subdirectory("${ABSL_SRC}" abseil EXCLUDE_FROM_ALL)
add_subdirectory("${PB_SRC}" protobuf EXCLUDE_FROM_ALL)

# 先用剛建好的 protoc 產生外掛本身所用的選項描述。
set(options_proto "${PBC_SRC}/protobuf-c/protobuf-c.proto")
add_custom_command(
  OUTPUT protobuf-c/protobuf-c.pb.cc protobuf-c/protobuf-c.pb.h
  COMMAND protobuf::protoc --cpp_out=${CMAKE_BINARY_DIR}
          -I${PBC_SRC} -I${PB_SRC}/src "${options_proto}"
  DEPENDS protobuf::protoc "${options_proto}"
  VERBATIM)
file(GLOB generator_sources "${PBC_SRC}/protoc-gen-c/*.cc")
add_executable(protoc-gen-c ${generator_sources} protobuf-c/protobuf-c.pb.cc)
target_compile_definitions(protoc-gen-c PRIVATE PACKAGE_STRING="protobuf-c 1.5.2")
target_include_directories(protoc-gen-c PRIVATE "${PBC_SRC}" "${PBC_SRC}/protobuf-c" "${CMAKE_BINARY_DIR}")
target_link_libraries(protoc-gen-c PRIVATE protobuf::libprotoc protobuf::libprotobuf)
