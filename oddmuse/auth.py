"""Authentication, authorization, banning, content filtering, and surge protection."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass

from .config import WikiConfig
from .storage import WikiStorage


@dataclass
class UserContext:
    """Resolved identity and permissions for the current HTTP request."""

    username: str = ""
    password: str = ""
    homepage: str = ""
    host: str = "127.0.0.1"
    is_admin: bool = False
    is_editor: bool = False


class WikiAuth:
    """Handles Oddmuse passwords, bans, edit permissions, and surge protection."""

    def __init__(self, config: WikiConfig, storage: WikiStorage) -> None:
        self.config = config
        self.storage = storage
        self._visitors: dict[str, list[float]] = {}

    # --- Password Checking ---

    def _hash_password(self, raw_pwd: str) -> str:
        fn = self.config.pass_hash_function.lower().strip()
        if not fn:
            return raw_pwd
        salted = (self.config.pass_salt + raw_pwd).encode("utf-8")
        if fn == "sha256":
            return hashlib.sha256(salted).hexdigest()
        if fn == "sha512":
            return hashlib.sha512(salted).hexdigest()
        if fn == "md5":
            return hashlib.md5(salted).hexdigest()
        return raw_pwd

    def _matches_password_list(self, candidate: str, allowed_space_sep: str) -> bool:
        if not candidate or not allowed_space_sep:
            return False
        hashed = self._hash_password(candidate)
        for secret in allowed_space_sep.split():
            if hmac.compare_digest(hashed, secret):
                return True
        return False

    def is_admin(self, pwd: str) -> bool:
        return self._matches_password_list(pwd, self.config.admin_pass)

    def is_editor(self, pwd: str) -> bool:
        if self.is_admin(pwd):
            return True
        return self._matches_password_list(pwd, self.config.edit_pass)

    def resolve_user(
        self,
        username: str = "",
        password: str = "",
        homepage: str = "",
        host: str = "127.0.0.1",
    ) -> UserContext:
        clean_user = re.sub(r"[\r\n]+", "", username).strip()
        return UserContext(
            username=clean_user,
            password=password,
            homepage=homepage.strip(),
            host=host,
            is_admin=self.is_admin(password),
            is_editor=self.is_editor(password),
        )

    # --- Banning & Content Rules ---

    def _extract_rules(self, page_id: str) -> list[str]:
        """Extract regex rules from Oddmuse BannedHosts / BannedContent pages.

        Lines starting with a single space contain a regex (optional `# comment` after whitespace).
        """
        if not page_id or not self.storage.page_exists(page_id):
            return []
        text = self.storage.get_page_content(page_id)
        rules: list[str] = []
        for line in text.splitlines():
            if not line.startswith(" "):
                continue
            rule = line.strip()
            if not rule or rule.startswith("#"):
                continue
            # Strip trailing `# comment`
            rule = re.sub(r"\s+#.*$", "", rule).strip()
            if rule:
                rules.append(rule)
        return rules

    def is_banned_host(self, host: str, username: str = "") -> bool:
        if not self.config.banned_hosts:
            return False
        for rule in self._extract_rules(self.config.banned_hosts):
            try:
                if re.search(rule, host, re.IGNORECASE):
                    return True
                if username and re.search(rule, username, re.IGNORECASE):
                    return True
            except re.error:
                continue
        return False

    def match_banned_content(self, *texts: str) -> str | None:
        """Return the matching BannedContent rule if any text matches, else None."""
        if not self.config.banned_content:
            return None
        rules = self._extract_rules(self.config.banned_content)
        for text in texts:
            if not text:
                continue
            for rule in rules:
                try:
                    if re.search(rule, text, re.IGNORECASE):
                        return rule
                except re.error:
                    continue
        return None

    # --- Permission Checks ---

    def is_comment_page(self, page_id: str) -> bool:
        if not self.config.comments_prefix:
            return False
        return page_id.startswith(self.config.comments_prefix)

    def can_read(self, user: UserContext) -> tuple[bool, str]:
        if not self.config.banned_can_read and not user.is_editor and self.is_banned_host(user.host, user.username):
            return False, "Reading not allowed: user, ip, or network is blocked."
        return True, ""

    def can_edit(self, page_id: str, user: UserContext, is_comment: bool = False) -> tuple[bool, str]:
        if user.is_admin:
            return True, ""
        if self.storage.is_site_locked():
            return False, "Editing not allowed: the site is currently locked."
        if self.storage.is_page_locked(page_id):
            return False, "Editing not allowed: this page is read-only."
        if page_id in self.config.admin_pages:
            return False, "Editing not allowed: this page is restricted to administrators."
        if page_id in (self.config.banned_hosts, self.config.banned_content) and self.config.admin_pass:
            return False, "Editing not allowed: only administrators can edit ban lists."
        if not user.is_editor:
            if self.is_banned_host(user.host, user.username):
                return False, "Editing not allowed: user, ip, or network is blocked."
            ea = self.config.edit_allowed
            if ea == 0:
                return False, "Editing not allowed: site is read-only."
            if ea == 2 and not self.is_comment_page(page_id):
                return False, "Editing not allowed: only comment pages may be edited."
            if ea == 3 and not is_comment:
                return False, "Editing not allowed: only adding comments is permitted."
        return True, ""

    # --- Surge Protection ---

    def check_surge_protection(self, host: str, user: UserContext, now: float | None = None) -> tuple[bool, str]:
        """Return (allowed, error_message). Admins and editors bypass surge protection."""
        if not self.config.surge_protection or user.is_editor:
            return True, ""
        ts = now if now is not None else time.time()
        window = float(self.config.surge_protection_time)
        limit = self.config.surge_protection_views
        history = [t for t in self._visitors.get(host, []) if ts - t <= window]
        history.append(ts)
        self._visitors[host] = history
        if len(history) > limit:
            return False, "Too many requests from your address. Please wait a moment and try again."
        return True, ""

    def reset_surge_protection(self) -> None:
        self._visitors.clear()
