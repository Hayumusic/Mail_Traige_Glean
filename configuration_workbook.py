from copy import deepcopy
from datetime import time, timedelta
from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile

from pydantic import ValidationError

from contract import Application, RoutingCluster, Settings, Window

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 2 * 1024 * 1024
APP_FIELDS = ("team", "aliases", "folder", "app_dl", "l2_escalation", "coverage",
              "shift_smes", "routing_dls", "access_request_dls", "shift_sdms")
LEGACY_APP_FIELDS = APP_FIELDS[:5]
CLUSTER_FIELDS = ("timezone", "team", "weekday_dl", "weekend_dl", "on_call_dl", "weekend", "on_call")
APP_HEADERS = ("Action", "Application", "Owning team", "Aliases", "Outlook folder", "Application DL", "L2 escalation DL")
CLUSTER_HEADERS = ("Action", "Cluster", "Time zone", "Weekday team", "Weekday DL",
                   "Weekend DL", "On-call DL", "Weekend team", "On-call team")
WINDOW_HEADERS = ("Cluster", "Time zone", "Start hour", "End hour", "Support team", "Timeline DL")
SERVICENOW_HEADER = ("Verified ServiceNow CC",)
DEFAULT_HEADERS = {"Applications": APP_HEADERS, "Routing Clusters": CLUSTER_HEADERS,
                   "Support Windows": WINDOW_HEADERS, "ServiceNow": SERVICENOW_HEADER}
LAYOUT_VERSION = 2
APPLICATION_SHEETS = {
    "Onshore Application": ("APAC", "UK", "US"),
    "Offshore Application": ("UK", "US"),
}
REFERENCE_SHEETS = {"Shift Timings": ["Description", "Details"],
                    "All Email Lookups": ["Names", "Name Aliases", "Email Id"],
                    "Context": ["Reference notes"]}
ADDRESS = re.compile(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+")
ACCESS_ONLY = " (Access Requests Only)"
SDM_DEFAULTS = "SDM Defaults"
SDM_HEADERS = ("Support shift", "SDM names", "SDM emails")


def application_headers(sheet_name, include_sdm=True):
    prefix = ("Applications", "Assignment Group", "DL Mapped For Application")
    if sheet_name == "Onshore Application":
        sme_headers = (("APAC Shift SME Names", "APAC Shift SME Email ids"), ("UK Shift SME Names",
                       "UK Shift SME Email ids"), ("US Shift SME Names", "US Shift SME Email Ids"))
    else:
        sme_headers = (("UK Shift SME Names", "UK Shift SME Email Ids"), ("US Shift SMEs", "US Shift Email Ids"))
    return prefix + tuple(label for shift, sme in zip(APPLICATION_SHEETS[sheet_name], sme_headers)
                          for label in (*sme, *((f"{shift} Shift SDM Names", f"{shift} Shift SDM Emails")
                                               if include_sdm else ())))


def split_items(value, delimiter):
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError("Enter names and email addresses as text.")
    values = (item.strip() for item in re.split(delimiter, value))
    return list({item.casefold(): item for item in values if item and item not in {"-", "—"}}.values())


def contacts(names, emails):
    return {"names": split_items(names, r"[,;\n]+"), "emails": split_items(emails, r"[\s,;]+")}


def shift_contacts(shifts, columns, stride, offset=0):
    return {shift: contacts(*columns[i*stride+offset:i*stride+offset+2])
            for i, shift in enumerate(shifts)
            if any(columns[i*stride+offset:i*stride+offset+2])}


def read_sdm_defaults(workbook, saved):
    if SDM_DEFAULTS not in workbook.sheetnames:
        return saved
    defaults = {}
    used = set()
    for row, (region, names, emails) in workbook_rows(workbook[SDM_DEFAULTS], SDM_HEADERS, 3, SDM_HEADERS):
        region = (region or "").upper() if isinstance(region, str) else ""
        if region not in {"APAC", "UK", "US"} or region in used:
            raise ValueError(f"{SDM_DEFAULTS}, row {row}: use APAC, UK or US once per shift.")
        used.add(region)
        group = contacts(names, emails)
        if group["names"] or group["emails"]:
            defaults[region] = group
    return defaults


def cell_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Enter application and assignment group as text.")
    return " ".join(value.split()) or None


def read_application_config(workbook, current):
    if set(APPLICATION_SHEETS) - set(workbook.sheetnames) or set(workbook.sheetnames) - {
        *APPLICATION_SHEETS, *REFERENCE_SHEETS, SDM_DEFAULTS
    }:
        raise ValueError("Use the Onshore Application and Offshore Application template sheets.")
    saved = current["value"]
    base = workbook_config(saved)
    applications = deepcopy(base["apps"])
    known = {name.casefold(): name for name in applications}
    touched = {}
    warnings = []
    for sheet_name, shifts in APPLICATION_SHEETS.items():
        sheet = workbook[sheet_name]
        actual = tuple(cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1), ()))
        action_column = actual[-1:] == ("Action",)
        plain = actual[:-1] if action_column else actual
        include_sdm = plain != application_headers(sheet_name, include_sdm=False)
        headers = application_headers(sheet_name, include_sdm) + (("Action",) if action_column else ())
        for row, values in workbook_rows(sheet, headers, 500, headers):
            try:
                original_name, team, raw_dl, *people = values
                name = cell_text(original_name)
                if not name:
                    raise ValueError("Enter an application name.")
                name = known.get(name.casefold(), name)
                if name in touched:
                    raise ValueError(f"This application already has a row: {name}.")
                touched[name] = row
                action = people.pop() if action_column else None
                if action is not None and str(action).casefold() not in {"upsert", "delete"}:
                    raise ValueError("Use Upsert or Delete in Action.")
                if action and action.casefold() == "delete":
                    if name not in applications:
                        raise ValueError("No saved entry matches this application.")
                    del applications[name]
                    continue
                app = dict(applications.get(name, {}))
                scoped = isinstance(raw_dl, str) and raw_dl.casefold().endswith(ACCESS_ONLY.casefold())
                # Split on spaces only when every resulting token is a valid address.
                text = raw_dl[:-len(ACCESS_ONLY)] if scoped else raw_dl
                addresses = split_items(text, r"[\s,;]+")
                if addresses and not all(ADDRESS.fullmatch(address) for address in addresses):
                    warnings.append(f"{sheet_name}, row {row}: {name} has a malformed application DL. Confirm the address.")
                    addresses = []
                app.update(team=cell_text(team), coverage=sheet_name.split()[0],
                           routing_dls=[] if scoped else addresses,
                           access_request_dls=addresses if scoped else [],
                           app_dl=addresses[0] if addresses and not scoped else None,
                           shift_smes=shift_contacts(shifts, people, 4 if include_sdm else 2))
                if include_sdm:
                    app["shift_sdms"] = shift_contacts(shifts, people, 4, 2)
                normalized = Application.model_validate(app).model_dump()
                applications[name] = {key: normalized[key] for key in APP_FIELDS}
            except ValidationError as exc:
                raise ValueError(describe_validation(sheet_name, row, exc)) from exc
            except ValueError as exc:
                raise ValueError(f"{sheet_name}, row {row}: {exc}") from exc
    context = deepcopy(saved.get("routing_context", {}))
    for sheet_name, default_header in REFERENCE_SHEETS.items():
        if sheet_name not in workbook.sheetnames:
            continue
        sheet = workbook[sheet_name]
        if (sheet.max_row or 0) > 501 or (sheet.max_column or 0) > 12:
            raise ValueError(f"{sheet_name}: reference sheet exceeds 501 rows or 12 columns.")
        rows = []
        for i, cells in enumerate(sheet.iter_rows(max_col=12), 1):
            if i > 501 or any(c.data_type in {"e", "f"} for c in cells):
                raise ValueError(f"{sheet_name}, row {i}: use reference values only, within 501 rows.")
            values = [str(cell.value).strip() if cell.value is not None else "" for cell in cells]
            while values and not values[-1]:
                values.pop()
            if values:
                rows.append(values)
        if sheet_name in context or (rows and rows != [default_header]):
            context[sheet_name] = rows
    prior_defaults = saved.get("sdm_defaults", {})
    defaults = read_sdm_defaults(workbook, prior_defaults)
    try:
        model = Settings.model_validate({"expected_revision": current["revision"], "apps": applications,
            "routing_mode": "application", "routing_clusters": base["routing_clusters"],
            "routing_context": context, "servicenow_cc": saved["servicenow_cc"], "sdm_defaults": defaults})
    except ValidationError as exc:
        raise ValueError(describe_validation("Configuration", 2, exc)) from exc
    return {"configuration": model.model_dump(),
            "applications": entry_changes(base["apps"], applications, touched), "clusters": [],
            "migrates_routing": saved.get("routing_mode") != "application",
            "context_changed": context != saved.get("routing_context", {}),
            "sdm_defaults_changed": defaults != prior_defaults,
            "servicenow_cc_changed": False, "warnings": warnings}


def export_application_configuration(config, prefill=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, shifts in APPLICATION_SHEETS.items():
        sheet = workbook.create_sheet(name)
        sheet.append([*application_headers(name), "Action"])
        sheet.freeze_panes = "B2"
        for i, cell in enumerate(sheet[1], 1):
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="253F36")
            sheet.column_dimensions[get_column_letter(i)].width = 37 if i != len(sheet[1]) else 15
        if not prefill:
            continue
        for app_name, app in sorted(config["apps"].items(), key=lambda entry: entry[0].casefold()):
            if app.get("coverage") != name.split()[0]:
                continue
            addresses = app.get("routing_dls") or ([app["app_dl"]] if app.get("app_dl") else [])
            scoped = app.get("access_request_dls") or []
            dl = "; ".join(addresses) if addresses else "; ".join(scoped) + ACCESS_ONLY if scoped else None
            fields = [app_name, app.get("team"), dl, *(
                "; ".join(app.get(role, {}).get(shift, {}).get(field, []))
                for shift in shifts for role in ("shift_smes", "shift_sdms") for field in ("names", "emails")), "Upsert"]
            sheet.append(fields)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    defaults_sheet = workbook.create_sheet(SDM_DEFAULTS)
    defaults_sheet.append(SDM_HEADERS)
    for i, cell in enumerate(defaults_sheet[1], 1):
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="253F36")
        defaults_sheet.column_dimensions[get_column_letter(i)].width = 38
    defaults = config.get("sdm_defaults", {}) if prefill else {}
    for shift in ("APAC", "UK", "US"):
        group = defaults.get(shift, {})
        defaults_sheet.append([shift, *("; ".join(group.get(field, [])) for field in ("names", "emails"))])
        for cell in defaults_sheet[defaults_sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    for name, headers in REFERENCE_SHEETS.items():
        sheet = workbook.create_sheet(name)
        rows = config.get("routing_context", {}).get(name, [headers]) if prefill else [headers]
        for row in rows:
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        for i in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(i)].width = 42
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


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
                for index, value in enumerate(["Upsert", name, *(fields.get(key) for key in LEGACY_APP_FIELDS)], 1):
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
    if set(APPLICATION_SHEETS).intersection(workbook.sheetnames):
        return read_application_config(workbook, current)
    if set(workbook.sheetnames) != {*DEFAULT_HEADERS, "Instructions"}:
        raise ValueError("Use the current five-sheet template. Download a fresh copy in Configuration.")
    saved = current["value"]
    original = workbook_config(saved)
    aliases = active_headers(saved)
    apps, app_rows = read_entries(workbook, "Applications", LEGACY_APP_FIELDS, original["apps"], aliases)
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
                if not apps[name].get("team"):
                    raise ValueError(f"Applications, row {row}: enter the owning team.")
                prior_routing = {key: value for key, value in original["apps"].get(name, {}).items()
                                 if key in APP_FIELDS and key not in LEGACY_APP_FIELDS}
                normalized = Application.model_validate({**prior_routing, **apps[name]}).model_dump()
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
    payload = {"apps": apps, "routing_clusters": clusters, "servicenow_cc": cc,
               "routing_mode": saved.get("routing_mode", "scheduled"), "routing_context": saved.get("routing_context", {}),
               "sdm_defaults": saved.get("sdm_defaults", {})}
    if saved.get("routing_clusters") is None and not migrated:
        payload.update(apps=saved["apps"], routing_clusters=None)
    try:
        model = Settings.model_validate({"expected_revision": current["revision"], **payload})
    except ValidationError as exc:
        raise ValueError(describe_validation("Configuration", 2, exc)) from exc
    return {"configuration": model.model_dump(), "applications": entry_changes(original["apps"], apps, app_rows),
            "clusters": entry_changes(original["routing_clusters"], clusters, cluster_rows),
            "migrates_routing": migrated, "servicenow_cc_changed": cc != saved["servicenow_cc"]}
