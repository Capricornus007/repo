#!/bin/bash
# protobuf-c-git 對 protobuf 36+ 的相容 patch。
#
# protobuf 36 的破壞性變更（相對於 protobuf-c 1.5.2 撰寫時）：
#   * FieldDescriptor::LABEL_* 枚舉常量整組移除（挪到 FieldDescriptorProto 命名空間）
#   * FieldDescriptor::label() / Label() 存取的 enum 數值被註解掉，最後整組移除，
#     只剩 is_required() / is_repeated() 兩個布林
#
# 策略：保留 protobuf-c 原有的 switch/case 結構不動（避免破壞控制流），
# 在 compat.h 提供：
#   * kLabelRequired/Optional/Repeated —— 與舊 enum 相同數值的 int 常量
#   * FieldLabel(d) —— 把 is_required()/is_repeated() 映射回舊 enum 數值
# 再用 sed 把改名/移除的 API 指向它們。
set -e

files="protoc-gen-c/c_bytes_field.cc protoc-gen-c/c_enum_field.cc protoc-gen-c/c_field.cc protoc-gen-c/c_helpers.cc protoc-gen-c/c_message_field.cc protoc-gen-c/c_primitive_field.cc protoc-gen-c/c_string_field.cc"

echo "protobuf-c compat: patching for protobuf 36"


# 0) protobuf 36 把 FieldDescriptorLite 整個型別刪了（合併進 FieldDescriptor），
#    先替換型別本身，再處理 LABEL_* 常數。
sed -i 's/google::protobuf::FieldDescriptorLite/google::protobuf::FieldDescriptor/g' $files

# 1) LABEL_* 常量 -> compat 常量（FieldDescriptor 與 FieldDescriptorLite 兩種寫法都要補）
sed -i 's/google::protobuf::FieldDescriptor::LABEL_REQUIRED/protobuf_c::compat::kLabelRequired/g' $files
sed -i 's/google::protobuf::FieldDescriptorLite::LABEL_REQUIRED/protobuf_c::compat::kLabelRequired/g' $files
sed -i 's/google::protobuf::FieldDescriptor::LABEL_OPTIONAL/protobuf_c::compat::kLabelOptional/g' $files
sed -i 's/google::protobuf::FieldDescriptorLite::LABEL_OPTIONAL/protobuf_c::compat::kLabelOptional/g' $files
sed -i 's/google::protobuf::FieldDescriptor::LABEL_REPEATED/protobuf_c::compat::kLabelRepeated/g' $files
sed -i 's/google::protobuf::FieldDescriptorLite::LABEL_REPEATED/protobuf_c::compat::kLabelRepeated/g' $files

# 2) label()/Label() 存取子已移除 -> compat::FieldLabel(d)（映射回舊 enum 數值）
sed -i 's/switch (descriptor_->label())/switch (protobuf_c::compat::FieldLabel(descriptor_))/g' $files
sed -i 's/switch (descriptor_->Label())/switch (protobuf_c::compat::FieldLabel(descriptor_))/g' $files
sed -i 's/descriptor_->Label() == protobuf_c::compat::/protobuf_c::compat::FieldLabel(descriptor_) == protobuf_c::compat::/g' $files
sed -i 's/GetLabelName(descriptor_->Label())/GetLabelName(protobuf_c::compat::FieldLabel(descriptor_))/g' $files
sed -i 's/descriptor_->label() == protobuf_c::compat::/protobuf_c::compat::FieldLabel(descriptor_) == protobuf_c::compat::/g' $files
sed -i 's/GetLabelName(descriptor_->label())/GetLabelName(protobuf_c::compat::FieldLabel(descriptor_))/g' $files

# 3) GetLabelName 的參數型別（enum）-> int
sed -i 's/GetLabelName(google::protobuf::FieldDescriptor::Label label)/GetLabelName(int label)/g' $files protoc-gen-c/c_helpers.h

# 4) compat.h 補常量與 helper（插在既有 namespace compat { 之後，不重開命名空間）
python3 - <<'PYEOF'
p = "protoc-gen-c/compat.h"
s = open(p).read()
anchor = "namespace protobuf_c {\n\nnamespace compat {\n"
assert anchor in s, "compat.h anchor not found"
shim = (
    "\n"
    "// protobuf 36 相容：FieldDescriptor::LABEL_* 常量與 label() 存取子整組移除。\n"
    "// kLabel* 復刻舊 enum 數值；FieldLabel() 由 is_required()/is_repeated()\n"
    "// 兩個布林映射回相同數值，讓原有 switch/case 結構繼續運作。\n"
    "static const int kLabelOptional = 1;\n"
    "static const int kLabelRequired = 2;\n"
    "static const int kLabelRepeated = 3;\n"
    "inline int FieldLabel(const google::protobuf::FieldDescriptor* d) {\n"
    "  return d->is_required() ? kLabelRequired : (d->is_repeated() ? kLabelRepeated : kLabelOptional);\n"
    "}\n"
)
s = s.replace(anchor, anchor + shim, 1)
open(p, "w").write(s)
print("compat.h patched")
PYEOF

echo "protobuf-c compat: done"
