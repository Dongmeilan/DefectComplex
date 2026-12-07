import re

SIGNATURE_CHANGE_TYPES = {
    "PARAMETER_INSERT",
    "PARAMETER_DELETE",
    "PARAMETER_TYPE_CHANGE",
    "PARAMETER_ORDERING_CHANGE",
    "PARAMETER_RENAMING",
    "METHOD_RENAMING",
    "INCREASING_ACCESSIBILITY_CHANGE",
    "DECREASING_ACCESSIBILITY_CHANGE",
    "RETURN_TYPE_CHANGE",
    "RETURN_TYPE_DELETE",
    "RETURN_TYPE_INSERT",
}

BODY_CHANGE_TYPES = {
    "CONDITION_EXPRESSION_CHANGE",
    "ALTERNATIVE_PART_INSERT",
    "ALTERNATIVE_PART_DELETE",
    "STATEMENT_PARENT_CHANGE",
    "STATEMENT_INSERT",
    "STATEMENT_DELETE",
    "STATEMENT_UPDATE",
    "STATEMENT_ORDERING_CHANGE",
    "ATTRIBUTE_TYPE_CHANGE",
    "REMOVING_ATTRIBUTE_MODIFIABILITY",
    "ATTRIBUTE_RENAMING",
}

FUNCTION_ADD_TYPES = {
    "ADDITIONAL_FUNCTIONALITY",
}

"""HIERARCHY_EVOLUTION_TYPES = {
    "PARENT_CLASS_CHANGE",
    "PARENT_CLASS_INSERT",
    "PARENT_INTERFACE_CHANGE",
    "PARENT_INTERFACE_INSERT",
    "ADDING_CLASS_DERIVABILITY",
    "REMOVING_CLASS_DERIVABILITY",
    "ADDING_METHOD_OVERRIDABILITY",
    "REMOVING_METHOD_OVERRIDABILITY",
}"""

def extract_changedistiller_types(result: str) -> set[str]:
    """
    从 ChangeDistiller 输出中提取 TYPE 字段。

    示例输入行：
    TYPE=STATEMENT_INSERT | SIGNIFICANCE=LOW | ENTITY=SYNCHRONIZED_STATEMENT: list

    返回：
    {"STATEMENT_INSERT", "STATEMENT_DELETE"}
    """
    if not result:
        return set()

    if not isinstance(result, str):
        result = str(result)

    change_types = set()

    for line in result.splitlines():
        line = line.strip()
        if not line:
            continue

        match = re.search(r"\bTYPE\s*=\s*([A-Z0-9_]+)", line)
        if match:
            change_types.add(match.group(1).strip().upper())

    return change_types

def map_to_benchmark_categories(change_details: set[str], has_dependency_invocation: bool = False) -> set[str]:
    categories = set()

    if change_details & SIGNATURE_CHANGE_TYPES:
        categories.add("SIGNATURE_CHANGE")
    if change_details & FUNCTION_ADD_TYPES:
        categories.add("FUNCTION_ADD")
    """
    如果变更行/变更语句包含父类、接口、外部对象、外部字段、外部方法调用：
       DEPENDENCY_INVOCATION_CHANGE
    否则：
       BEHAVIORAL_LOCAL_CHANGE
    """
    if change_details & BODY_CHANGE_TYPES:
        if has_dependency_invocation:
            categories.add("DEPENDENCY_INVOCATION_CHANGE")
        else:
            categories.add("BEHAVIORAL_LOCAL_CHANGE")

    return categories