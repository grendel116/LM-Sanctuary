"""Messages backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

from shell.modules import BackendModuleManifest


def _blueprints():
    from messages.routes.mail import messages_bp

    return (messages_bp,)


def _resolve_identity():
    from messages.services.identity_anchor import resolve_identity_anchor

    return resolve_identity_anchor()


def _prepare_primary_email(data: dict, *, mode: str = "imap"):
    from messages.services.identity_anchor import prepare_primary_email_onboarding

    return prepare_primary_email_onboarding(data, mode=mode)


def _commit_primary_email(prepared: dict):
    from messages.services.identity_anchor import commit_primary_email_onboarding

    return commit_primary_email_onboarding(prepared)


MODULE = BackendModuleManifest(
    id="messages",
    title="Messages & Self-Hosted Email",
    version="2.0.0",
    blueprints=_blueprints,
    capabilities={
        "identity.anchor": _resolve_identity,
        "messages.prepare_primary_email": _prepare_primary_email,
        "messages.commit_primary_email": _commit_primary_email,
    },
)
