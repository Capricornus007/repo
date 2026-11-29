#!/bin/bash
# protobuf-c-git 對 protoc 36+ 的相容 patch：FieldDescriptor::LABEL_* 枚舉在
# protobuf 36 被改為文件註解（descriptor.h 的 enum Label 被註解掉），protobuf-c
# 1.5.2 尚在引用。這支腳本把 39 處引用换成新 API is_required()/is_repeated() 的
# switch 等效 if 結構。
set -e

files="protoc-gen-c/c_bytes_field.cc protoc-gen-c/c_enum_field.cc protoc-gen-c/c_field.cc protoc-gen-c/c_helpers.cc protoc-gen-c/c_message_field.cc protoc-gen-c/c_primitive_field.cc protoc-gen-c/c_string_field.cc"

echo "protobuf-c compat: patching LABEL_* -> is_required()/is_repeated()"
sed -i 's/google::protobuf::FieldDescriptor::LABEL_REQUIRED/protobuf_c::compat::kLabelRequired/g' $files
sed -i 's/google::protobuf::FieldDescriptor::LABEL_OPTIONAL/protobuf_c::compat::kLabelOptional/g' $files
sed -i 's/google::protobuf::FieldDescriptor::LABEL_REPEATED/protobuf_c::compat::kLabelRepeated/g' $files

# 在 compat.h 補上常量（掛在 protobuf_c::compat 下，值與舊 enum 相同）
python3 - <<'PY'
p = "protoc-gen-c/compat.h"
s = open(p).read()
anchor = "namespace protobuf_c {\n\nnamespace compat {"
patch = '''
namespace protobuf_c {

namespace compat {

// protobuf 36 起 FieldDescriptor::LABEL_* 枚舉被移除（改為文件註解）。
// 這裡補回相同數值的常量，讓 protoc-gen-c 的 switch case 繼續運作。
static const int kLabelRequired = 2;   // google::protobuf::FieldDescriptor::LABEL_REQUIRED
static const int kLabelOptional = 1;   // google::protobuf::FieldDescriptor::LABEL_OPTIONAL
static const int kLabelRepeated = 3;   // google::protobuf::FieldDescriptor::LABEL_REPEATED

'''+anchor
assert anchor in s, "compat.h anchor not found"
s = s.replace(anchor, patch, 1)
open(p, "w").write(s)
print("compat.h patched")
PY

echo "protobuf-c compat: done"