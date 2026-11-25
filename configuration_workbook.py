from copy import deepcopy
from datetime import time, timedelta
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from pydantic import ValidationError

from contract import Application, RoutingCluster, Settings, Window

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 2 * 1024 * 1024
APP_FIELDS = ("team", "aliases", "folder", "app_dl", "l2_escalation")
CLUSTER_FIELDS = ("timezone", "team", "weekday_dl", "weekend_dl", "on_call_dl", "weekend", "on_call")
APP_HEADERS = ("Action", "Application", "Owning team", "Aliases", "Outlook folder", "Application DL", "L2 escalation DL")
CLUSTER_HEADERS = ("Action", "Cluster", "Time zone", "Weekday team", "Weekday DL",
                   "Weekend DL", "On-call DL", "Weekend team", "On-call team")
WINDOW_HEADERS = ("Cluster", "Time zone", "Start hour", "End hour", "Support team", "Timeline DL")
SERVICENOW_HEADER = ("Verified ServiceNow CC",)
DEFAULT_HEADERS = {"Applications": APP_HEADERS, "Routing Clusters": CLUSTER_HEADERS,
                   "Support Windows": WINDOW_HEADERS, "ServiceNow": SERVICENOW_HEADER}
LAYOUT_VERSION = 2


def active_headers(config):
    return config.get("template_headers", {}) if config.get("template_layout_version") == LAYOUT_VERSION else {}


def template_layout(config):
    saved = active_headers(config)
    return {name: [{"default": default, "label": saved.get(name, headers)[index]}
                   for index, default in enumerate(headers)]
            for name, headers in DEFAULT_HEADERS.items()}


def workbook_config(config):
    """Convert pre-cluster settings for export without changing a saved version."""
    if config.get("routing_clusters") is not None:
        return config
    clusters = {}
    apps = {}
    for name, application in config["apps"].items():
        apps[name] = {key: application.get(key) for key in APP_FIELDS if key in application}
        if application.get("timezone"):
            label = f"{application['timezone']} / {name}"
            clusters[label] = {key: application.get(key) for key in (*CLUSTER_FIELDS, "windows")
                               if key in application}
    return {**config, "apps": apps, "routing_clusters": clusters}


def normalize_template_headers(supplied):
    if set(supplied) != set(DEFAULT_HEADERS):
        raise ValueError("Provide headings for all four configuration sheets.")
    result = {}
    for name, defaults in DEFAULT_HEADERS.items():
        labels = supplied[name]
        if len(labels) != len(defaults):
            raise ValueError(f"{name}: keep all columns in the template.")
        labels = [label.strip() or default for label, default in zip(labels, defaults)]
        for index, label in enumerate(labels):
            if not label.isprintable() or len(label) > 60:
                raise ValueError(f"{name}: headings must be printable and at most 60 characters.")
            if any(label.casefold() == other.casefold() for i, other in enumerate(defaults) if i != index):
                raise ValueError(f"{name}: a heading cannot use the default name of a different column.")
        if len({label.casefold() for label in labels}) != len(labels):
            raise ValueError(f"{name}: headings must be unique.")
        result[name] = labels
    return result


def export_configuration(path, config, prefill=False):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    workbook = load_workbook(path)
    def set_value(cell, value):
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"

    try:
        for name, columns in template_layout(config).items():
            sheet = workbook[name]
            for index, column in enumerate(columns, 1):
                label = column["label"]
                set_value(sheet.cell(1, index), label)
                dimension = sheet.column_dimensions[get_column_letter(index)]
                dimension.width = max(dimension.width, len(label) + 3)
        if prefill:
            values = workbook_config(config)
            for row, (name, app) in enumerate(sorted(values["apps"].items()), 2):
                fields = {**app, "aliases": "; ".join(app.get("aliases", []))}
                for index, value in enumerate(["Upsert", name, *(fields.get(key) for key in APP_FIELDS)], 1):
                    set_value(workbook["Applications"].cell(row, index), value)
            window_row = 2
            for row, (name, cluster) in enumerate(sorted(values["routing_clusters"].items()), 2):
                for index, value in enumerate(["Upsert", name, *(cluster.get(key) for key in CLUSTER_FIELDS)], 1):
                    set_value(workbook["Routing Clusters"].cell(row, index), value)
                for window in cluster.get("windows", []):
                    cells = [name, *(window.get(key) for key in ("zone", "start", "end", "team", "dl"))]
                    for index, value in enumerate(cells, 1):
                        set_value(workbook["Support Windows"].cell(window_row, index), value)
                    window_row += 1
            set_value(workbook["ServiceNow"].cell(2, 1), config.get("servicenow_cc"))
        output = BytesIO()
        workbook.save(output)
        return output.getvalue()
    finally:
        workbook.close()


def workbook_rows(sheet, headers, limit, aliases):
    if (sheet.max_row or 0) > limit + 1 or (sheet.max_column or 0) > len(headers):
        raise ValueError(f"{sheet.title}: too many rows or unexpected columns.")
    rows = sheet.iter_rows(max_col=len(headers))
    head = next(rows, ())
    if len(head) != len(headers) or any(
            cell.value not in (default, alias)
            for cell, default, alias in zip(head, headers, aliases)):
        raise ValueError(f"{sheet.title}: headers differ from the template.")
    for row_num, cells in enumerate(rows, 2):
        if row_num > limit + 1:
            raise ValueError(f"{sheet.title}: too many rows.")
        if any(c.data_type in {"f", "e"} for c in cells):
            raise ValueError(f"{sheet.title}, row {row_num}: replace formulas or errors with values.")
        values = tuple(c.value.strip() if isinstance(c.value, str) else c.value for c in cells)
        if any(value not in (None, "") for value in values):
            yield row_num, [None if value == "" else value for value in values]


def as_hour(value):
    if type(value) is int:
        return value
    if isinstance(value, time) and (value.minute, value.second, value.microsecond) == (0, 0, 0):
        return value.hour
    if value == timedelta(days=1):
        return 24
    if isinstance(value, str) and value.endswith(":00") and value[:-3].isdigit():
        return int(value[:-3])
    return value


def open_configuration(raw):
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    if len(raw) > MAX_UPLOAD:
        raise ValueError("Upload an Excel workbook of 2 MB or less.")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 180 or sum(item.file_size for item in entries) > 12 * 1024 * 1024:
                raise ValueError("The workbook expands beyond the import limit.")
            if any(item.filename.lower().startswith(("xl/externallinks/", "xl/embeddings/"))
                   or item.filename.lower().endswith("vbaproject.bin") for item in entries):
                raise ValueError("Remove links to other workbooks, macros, and embedded files.")
        return load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    except (BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise ValueError("Open the template in Excel and save it as an .xlsx workbook.") from exc


def preview_configuration(raw, current):
    workbook = open_configuration(raw)
    try:
        return read_configuration(workbook, current)
    finally:
        workbook.close()


def describe_validation(sheet, row, exc):
    problem = exc.errors(include_input=False)[0]
    path = ".".join(str(part) for part in problem["loc"])
    return f"{sheet}, row {row}: {path}: {problem['msg']}."


def read_entries(workbook, sheet_name, fields, originals, aliases):
    entries = deepcopy(originals)
    touched = {}
    header = DEFAULT_HEADERS[sheet_name]
    for row, values in workbook_rows(workbook[sheet_name], header, 500, aliases.get(sheet_name, header)):
        action, name, *details = values
        if not isinstance(name, str) or not name:
            raise ValueError(f"{sheet_name}, row {row}: enter a name.")
        if name in touched:
            raise ValueError(f"{sheet_name}, row {row}: this name already has a row.")
        if any(existing.casefold() == name.casefold() and existing != name for existing in entries):
            raise ValueError(f"{sheet_name}, row {row}: match the capitalization of the saved name.")
        if action is not None and (not isinstance(action, str) or action.casefold() not in {"upsert", "delete"}):
            raise ValueError(f"{sheet_name}, row {row}: use Upsert or Delete in Action.")
        touched[name] = row
        if isinstance(action, str) and action.casefold() == "delete":
            if name not in entries:
                raise ValueError(f"{sheet_name}, row {row}: no saved entry matches this name.")
            del entries[name]
            continue
        data = dict(zip(fields, details))
        if sheet_name == "Applications":
            value = data["aliases"]
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{sheet_name}, row {row}: enter aliases separated by semicolons.")
            data["aliases"] = [alias.strip() for alias in (value or "").split(";") if alias.strip()]
        else:
            data["windows"] = []
        entries[name] = data
    return entries, touched


def entry_changes(before, after, touched):
    changes = []
    for name in touched:
        if name not in after:
            changes.append({"name": name, "kind": "Deleted", "fields": []})
        else:
            previous = before.get(name, {})
            fields = [key for key in after[name] if previous.get(key) != after[name][key]]
            kind = "Added" if name not in before else "Updated" if fields else "Unchanged"
            changes.append({"name": name, "kind": kind, "fields": fields})
    return changes


def read_configuration(workbook, current):
    if set(workbook.sheetnames) != {*DEFAULT_HEADERS, "Instructions"}:
        raise ValueError("Use the current five-sheet template. Download a fresh copy in Configuration.")
    saved = current["value"]
    original = workbook_config(saved)
    aliases = active_headers(saved)
    apps, app_rows = read_entries(workbook, "Applications", APP_FIELDS, original["apps"], aliases)
    clusters, cluster_rows = read_entries(workbook, "Routing Clusters", CLUSTER_FIELDS, original["routing_clusters"], aliases)
    for row, values in workbook_rows(workbook["Support Windows"], WINDOW_HEADERS, 12000,
                                     aliases.get("Support Windows", WINDOW_HEADERS)):
        name, zone, start, end, team, dl = values
        if not isinstance(name, str) or name not in cluster_rows or name not in clusters:
            raise ValueError(f"Support Windows, row {row}: include the cluster as an Upsert on Routing Clusters.")
        window = {"zone": zone or clusters[name]["timezone"], "start": as_hour(start), "end": as_hour(end),
                  "team": team, "dl": dl}
        try:
            clusters[name]["windows"].append(Window.model_validate(window).model_dump())
        except ValidationError as exc:
            raise ValueError(describe_validation("Support Windows", row, exc)) from exc
    for name, row in app_rows.items():
        if name in apps:
            try:
                normalized = Application.model_validate(apps[name]).model_dump()
                apps[name] = {key: normalized[key] for key in APP_FIELDS}
            except ValidationError as exc:
                raise ValueError(describe_validation("Applications", row, exc)) from exc
    for name, row in cluster_rows.items():
        if name in clusters:
            try:
                normalized = RoutingCluster.model_validate(clusters[name]).model_dump()
                clusters[name] = {key: normalized[key] for key in (*CLUSTER_FIELDS, "windows")}
            except ValidationError as exc:
                raise ValueError(describe_validation("Routing Clusters", row, exc)) from exc
    cc = saved["servicenow_cc"]
    for row, values in workbook_rows(workbook["ServiceNow"], SERVICENOW_HEADER, 1,
                                     aliases.get("ServiceNow", SERVICENOW_HEADER)):
        cc = values[0]
    migrated = saved.get("routing_clusters") is None and bool(app_rows or cluster_rows)
    payload = {"apps": apps, "routing_clusters": clusters, "servicenow_cc": cc}
    if saved.get("routing_clusters") is None and not migrated:
        payload.update(apps=saved["apps"], routing_clusters=None)
    try:
        model = Settings.model_validate({"expected_revision": current["revision"], **payload})
    except ValidationError as exc:
        raise ValueError(describe_validation("Configuration", 2, exc)) from exc
    return {"configuration": model.model_dump(), "applications": entry_changes(original["apps"], apps, app_rows),
            "clusters": entry_changes(original["routing_clusters"], clusters, cluster_rows),
            "migrates_routing": migrated, "servicenow_cc_changed": cc != saved["servicenow_cc"]}
