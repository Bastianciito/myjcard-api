import ast
import io
import tokenize


def python_comments(source: str) -> list[str]:
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    comments = [token.string for token in tokens if token.type == tokenize.COMMENT]
    statements = [node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Expr)]
    texts = [
        value.value
        for value in statements
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    ]
    return comments + texts
