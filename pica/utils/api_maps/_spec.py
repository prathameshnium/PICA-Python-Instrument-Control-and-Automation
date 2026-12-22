"""Shared field-spec helpers and semantic validators for Option 1B API maps."""

import math


def field_spec(
    name,
    kind,
    getter,
    *,
    aliases=(),
    unit="",
    numeric=None,
    numeric_list=False,
    min_val=None,
    max_val=None,
    strict_min=False,
    nonzero=False,
    min_abs=None,
    max_abs=None,
    is_dir=False,
    is_visa=False,
    is_mode=False,
    active_when=None,
    mode_bounds=None,
    custom_validator=None,
    choices=(),
    choice_aliases=None,
    allow_unlisted=False,
    on_change=None,
    attr=None,
    label_attr=None,
    label_fmt="{value}",
    value_map=None,
    disabled_widget_attrs=(),
):
    """Build one reviewed Parameter API field descriptor."""
    return {
        "name": name,
        "kind": kind,
        "getter": getter,
        "aliases": tuple(aliases),
        "unit": unit,
        "numeric": numeric,
        "numeric_list": bool(numeric_list),
        "min_val": min_val,
        "max_val": max_val,
        "strict_min": bool(strict_min),
        "nonzero": bool(nonzero),
        "min_abs": min_abs,
        "max_abs": max_abs,
        "is_dir": bool(is_dir),
        "is_visa": bool(is_visa),
        "is_mode": bool(is_mode),
        "active_when": active_when,
        "mode_bounds": mode_bounds,
        "custom_validator": custom_validator,
        "choices": choices,
        "choice_aliases": dict(choice_aliases or {}),
        "allow_unlisted": bool(allow_unlisted),
        "on_change": on_change,
        "attr": attr,
        "label_attr": label_attr,
        "label_fmt": label_fmt,
        "value_map": dict(value_map or {}),
        "disabled_widget_attrs": tuple(disabled_widget_attrs),
    }


def validate_ramp_table_text(value):
    """Validate Low-T caps syntax ('77:0.3, 100:0.5, else:5')."""
    text = str(value).strip()
    if not text:
        raise ValueError("Low-T Caps (K:K/min) cannot be empty.")
    has_entry = False
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(
                f"Low-T Caps entry '{part}' must be 'TempK:Rate' or 'else:Rate'."
            )
        lhs, rhs = [p.strip() for p in part.split(":", 1)]
        if "_" in lhs or "_" in rhs:
            raise ValueError(f"Low-T Caps entry '{part}' contains an invalid underscore.")
        try:
            rate = float(rhs)
        except ValueError as exc:
            raise ValueError(f"Low-T Caps rate '{rhs}' must be a positive number.") from exc
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"Low-T Caps rate '{rhs}' must be a positive finite number.")
        if lhs.lower() != "else":
            try:
                temp = float(lhs)
            except ValueError as exc:
                raise ValueError(
                    f"Low-T Caps threshold '{lhs}' must be a temperature in K or 'else'."
                ) from exc
            if not math.isfinite(temp) or temp <= 0:
                raise ValueError(
                    f"Low-T Caps threshold '{lhs}' must be a positive temperature in K."
                )
        has_entry = True
    if not has_entry:
        raise ValueError("Low-T Caps (K:K/min) needs at least one 'TempK:Rate' entry.")


def attr_getter(attr_name):
    return lambda app, _a=attr_name: getattr(app, _a)


def dict_getter(dict_attr, key):
    return lambda app, _d=dict_attr, _k=key: getattr(app, _d)[_k]


def nested_entry_getter(dict_attr, key, inner="entry"):
    return lambda app, _d=dict_attr, _k=key, _i=inner: getattr(app, _d)[_k][_i]


def nested_key_getter(dict_attr, outer_key, inner_key):
    return lambda app, _d=dict_attr, _o=outer_key, _i=inner_key: getattr(app, _d)[_o][_i]


def default_running_check(app):
    for attr in ("is_running", "running", "is_monitoring", "polling_active", "output_live"):
        if hasattr(app, attr):
            if bool(getattr(app, attr, False)):
                return True
    state = getattr(app, "experiment_state", None)
    if state is not None and str(state).strip().lower() not in ("", "idle", "none"):
        return True
    return False


def default_data_path_getter(app):
    for attr in (
        "data_filepath",
        "data_file",
        "output_filepath",
        "csv_filepath",
        "csv_path",
        "current_filepath",
        "log_filepath",
        "txt_filepath",
        "dat_filepath",
        "save_filepath",
        "filepath",
    ):
        val = getattr(app, attr, None)
        if val:
            return str(val)
    fp_list = getattr(app, "freq_filepaths", None)
    if isinstance(fp_list, (list, tuple)) and fp_list:
        return str(fp_list[-1])
    return ""
