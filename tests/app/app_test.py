"""Tests for the bare @cycls._app decorator: user function returns an ASGI app."""
import cycls
from cycls._app import App
from cycls._app.auth import User
from cycls._app.db import workspace


def test_app_decorator_returns_app():
    @cycls.app()
    def my_service():
        from fastapi import FastAPI
        return FastAPI()

    assert isinstance(my_service, App)
    assert my_service.name == "my-service"


def test_app_custom_name():
    @cycls.app(name="custom-name")
    def my_service():
        return object()

    assert my_service.name == "custom-name"


def test_app_and_agent_take_deploy_options_defaults_unchanged():
    @cycls.app()
    def plain():
        return object()

    @cycls.app(cpu=2, concurrency=10, timeout=900, max_instances=3)
    def tuned():
        return object()

    @cycls.agent(volumes={"/workspace": cycls.Volume("bot-chats")}, cpu=4, max_instances=2)
    def bot(context):
        yield ""

    assert plain.spec == {"memory": "1Gi", "timeout": 3600, "volumes": "{}"}   # the platform's own cpu, concurrency, instances
    assert {k: tuned.spec[k] for k in ("cpu", "concurrency", "timeout", "max_instances")} == \
        {"cpu": 2, "concurrency": 10, "timeout": 900, "max_instances": 3}
    assert (bot.spec["cpu"], bot.spec["max_instances"], bot.spec["timeout"]) == (4, 2, 3600)
    assert "concurrency" not in bot.spec


def test_app_is_callable():
    @cycls.app()
    def simple():
        return "asgi-app-sentinel"

    assert simple() == "asgi-app-sentinel"


def test_app_pip_merged_with_base():
    @cycls.app(image=cycls.Image().pip("httpx"))
    def svc():
        return None

    assert "httpx" in svc.pip
    assert any("hypercorn" in p for p in svc.pip)


def test_app_rejects_non_jwt_auth():
    """App.auth must be a cycls.JWT instance (e.g. Clerk) or None."""
    import pytest
    with pytest.raises(TypeError):
        @cycls.app(auth=True)
        def svc():
            return None


def test_app_accepts_jwt_auth_and_exposes_deps():
    """auth=cycls.Clerk(...) wires app.auth and app.workspace as FastAPI Depends."""
    @cycls.app(auth=cycls.Clerk())
    def svc():
        from fastapi import FastAPI
        return FastAPI()

    # Both deps are FastAPI Depends instances, lazily built.
    from fastapi.params import Depends as DependsParam
    assert isinstance(svc.auth, DependsParam)
    assert isinstance(svc.workspace, DependsParam)


def test_app_no_auth_means_deps_raise():
    """Accessing .auth or .workspace without configuring auth raises."""
    import pytest
    @cycls.app()
    def svc():
        return object()

    with pytest.raises(RuntimeError, match="auth=..."):
        _ = svc.auth
    with pytest.raises(RuntimeError, match="auth=..."):
        _ = svc.workspace


def test_workspace_subject_personal(tmp_path):
    assert workspace(User(id="user_abc"), tmp_path).subject == "user_abc"


def test_workspace_subject_org_member(tmp_path):
    assert workspace(User(id="user_abc", org_id="org_xyz"), tmp_path).subject == "org_xyz:user_abc"


def test_workspace_round_trip(tmp_path):
    """`workspace(ws.subject)` reproduces `workspace(user)`."""
    for u in [User(id="user_abc"), User(id="user_abc", org_id="org_xyz")]:
        ws_a = workspace(u, tmp_path)
        ws_b = workspace(ws_a.subject, tmp_path)
        assert ws_a == ws_b


def test_every_exported_name_actually_resolves():
    """`_EXPORTS` is a lazy map, so a name listed here but missing from its module only fails at
    deploy, inside someone's agent file. Touch them all once instead."""
    import cycls
    missing = []
    for name in cycls.__all__:
        try:
            getattr(cycls, name)
        except AttributeError as e:
            missing.append(f"{name}: {e}")
    assert not missing
