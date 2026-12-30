"""Keep the phone's native login region across device and session changes."""

import re


FIELDS = (("provinceCode", "province_code", "province", r"[0-9]{3}"),
          ("cityCode", "city_code", "city", r"[0-9]{3,4}"))


def native_login_region(body):
    """Extract available region codes without inventing a default province."""
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ValueError("Invalid native login region")
    region = {}
    for native_key, key, _, pattern in FIELDS:
        value = body.get(native_key)
        if value is None or isinstance(value, str) and value.strip().lower() in (
                "", "null", "(null)", "<null>"):
            continue
        if type(value) not in (str, int) or not re.fullmatch(pattern, str(value)):
            raise ValueError("Invalid native login region")
        region[key] = str(value)
    return region


def remember_login_region(profile, region=None):
    """Merge returned fields with saved account data and reuse it for H5 login."""
    saved = {}
    for source in (profile.get("login_region"), region):
        if not isinstance(source, dict):
            continue
        for _, key, _, pattern in FIELDS:
            value = source.get(key)
            if isinstance(value, str) and re.fullmatch(pattern, value):
                saved[key] = value
    if saved:
        profile["login_region"] = saved
        for _, key, option, _ in FIELDS:
            if key in saved:
                profile[option] = saved[key]
    return saved
