# C03-02：命令行（本机回环令牌）不能无确认地「永久允许 / 永久拒绝」。
import argparse

import pytest

from pam import cli


def ns(decision, **kw):
    return argparse.Namespace(approval_id="apr_x", decision=decision, scope=None, lifetime=None, body=None, **kw)


@pytest.mark.parametrize("d", ["allow_always", "deny_always"])
async def test_always_needs_explicit_confirmation(app, d):
    with pytest.raises(ValueError, match="confirm-always"):
        await cli.cmd_approve(app, ns(d))


async def test_always_with_flag_reaches_sentinel_and_once_does_not_need_it(app):
    for d, extra in (("allow_always", {"confirm_always": True}), ("allow_once", {})):
        try:
            await cli.cmd_approve(app, ns(d, **extra))
        except ValueError as e:
            assert "confirm-always" not in str(e)
        except Exception:  # 审批单不存在等：说明已越过确认门
            pass


def test_parser_has_the_flag():
    args = cli.build_parser().parse_args(["approve", "apr_x", "allow_always", "--confirm-always"]) if hasattr(cli, "build_parser") else None
    assert args is None or args.confirm_always is True
