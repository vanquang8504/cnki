import json

from app.cookie_json import escape_ecp_login_stuts_in_json_body


def test_escape_ecp_login_stuts():
    broken = (
        '{"cookie": "SID=1; Ecp_LoginStuts='
        '{"IsAutoLogin":true,"UserName":"a@b.com","Members":null}'
        '; LID=x", "language": "cn"}'
    )
    try:
        json.loads(broken)
        raise AssertionError("expected broken JSON")
    except json.JSONDecodeError:
        pass

    fixed = escape_ecp_login_stuts_in_json_body(broken)
    obj = json.loads(fixed)
    assert "IsAutoLogin" in obj["cookie"]
    assert obj["language"] == "cn"
    assert escape_ecp_login_stuts_in_json_body(fixed) == fixed


if __name__ == "__main__":
    test_escape_ecp_login_stuts()
    print("ok")
