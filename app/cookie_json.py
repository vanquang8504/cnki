"""Sửa cookie dán thô vào JSON body (Ecp_LoginStuts={...} chứa dấu \")."""

from __future__ import annotations

import re

# Ecp_LoginStuts={"IsAutoLogin":true,...} — dấu " làm gãy JSON nếu chưa escape
_ECP_LOGIN_RE = re.compile(
    r"(Ecp_LoginStuts\s*=\s*)\{([^{}]*)\}",
    flags=re.IGNORECASE,
)


def escape_ecp_login_stuts_in_json_body(raw: str) -> str:
    """
    Trong raw JSON request: escape \" bên trong giá trị Ecp_LoginStuts={...}
    nếu chưa escape. Cookie đã đúng (\\") giữ nguyên.
    """
    if not raw or "Ecp_LoginStuts" not in raw:
        return raw

    def _repl(m: re.Match[str]) -> str:
        prefix, inner = m.group(1), m.group(2)
        # Đã escape rồi → không đụng
        if '\\"' in inner:
            return m.group(0)
        if '"' not in inner:
            return m.group(0)
        return prefix + "{" + inner.replace('"', '\\"') + "}"

    return _ECP_LOGIN_RE.sub(_repl, raw)
