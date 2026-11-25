"use strict";

const content = document.querySelector("#content");
const dialog = document.querySelector("#detail");
const detailContent = document.querySelector("#detail-content");
let insightExport = false;
let identity, activeWork, view = "work", query = "", offset = 0, dirty = false;
let detailRequest = 0, pageRequest = 0, stream;
let feedbackQuery = "";
let settingsSnapshot = null;
let filters = {application:"", priority:"", disposition:""};
const routes = {intake:"/intake",work:"/work",review:"/work",runs:"/runs",quality:"/quality",
  dashboard:"/dashboard",settings:"/settings",audit:"/audit"};
const labels = {intake:"Mail Intake",work:"Operations Queue",review:"Needs Review",runs:"Glean Runs",
  quality:"Feedback & AI Quality", dashboard:"Executive Dashboard",settings:"Configuration",audit:"Audit"};
const browsable = ["intake","work","review"];

function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
}
const show = (value, fallback="Unknown") => escape(value ?? fallback);
const badge = (value, kind="") => '<span class="badge '+kind+'">'+show(value)+'</span>';
const date = value => value ? new Date(value).toLocaleString([], {dateStyle:"medium",timeStyle:"short"}) : "Unknown";
const list = values => values?.length ? "<ul>"+values.map(value => "<li>"+show(value)+"</li>").join("")+"</ul>" : "";
const display = value => value && typeof value === "object" ? JSON.stringify(value) : (value ?? "Unknown");
const fact = (key, value) => "<div><dt>"+show(key)+"</dt><dd>"+show(display(value))+"</dd></div>";
const title = (heading, note) => "<h1>"+show(heading)+"</h1><p class=sub>"+show(note)+"</p>";

function toast(text) {
  const item = document.querySelector("#toast");
  item.textContent = text;
  item.hidden = false;
}
async function api(path, method="GET", data) {
  const response = await fetch(path.startsWith("/auth") ? path : "/api/v1"+path, {
    method, headers: data === undefined ? {} : {"Content-Type":"application/json", "X-CSRF-Token":identity?.csrf ?? ""},
    body: data === undefined ? undefined : JSON.stringify(data)
  });
  if (response.status === 401) throw new Error("Sign in to continue");
  const value = await response.json();
  if (!response.ok) throw new Error((value.fields?.length ? value.detail+": "+value.fields.join(", ") : value.detail) || "Request failed");
  return value;
}

function table(head, rows) {
  return '<div class="table-scroll"><table><thead><tr>'+head.map(h=>"<th scope=col>"+show(h)+"</th>").join("")+
    "</tr></thead><tbody>"+(rows.join("") || '<tr><td colspan="'+head.length+'">No results available.</td></tr>')+"</tbody></table></div>";
}
const tr = cells => "<tr>"+cells.map(c=>"<td>"+c+"</td>").join("")+"</tr>";

function stats(values) {
  return '<div class=stats>'+values.map(([label,value])=>'<div class=stat><span class=sub>'+show(label)+
    '</span><b>'+show(value)+'</b></div>').join("")+'</div>';
}
function searchBar(placeholder, choices=null) {
  const options = (name,label,values) => '<label>'+label+'<select name="'+name+'"><option value="">All</option>'+
    values.map(value=>'<option'+(filters[name]===value?' selected':'')+'>'+show(value)+'</option>').join("")+'</select></label>';
  return '<form id=search class=toolbar><label>Search<input name=query value="'+escape(query)+'" placeholder="'+placeholder+'"></label>'+
    (choices ? options("application","Application",choices)+options("priority","Priority",["P1","P2","P3","P4"])+
      options("disposition","Work status",["New","Existing","Uncertain"]) : "")+'<button class=btn>Apply</button></form>';
}
function pager(total, noun) {
  return '<div class=pager><span class=sub>'+show(total)+' '+noun+'</span>'+
    (offset ? '<button data-offset="'+Math.max(0,offset-50)+'" class="btn secondary">Previous</button>' : "")+
    (offset+50<total ? '<button data-offset="'+(offset+50)+'" class="btn secondary">Next</button>' : "")+'</div>';
}
const workButton = (id, label="Review") => '<button class="btn secondary" data-work="'+escape(id)+'">'+show(label)+'</button>';
const ticketText = i => i.tickets.map(t=>t.reference+(t.verification==="email_only"?" (email only)":"")).join(", ");
function renderIntake(data) {
  return title("Mail Intake","Review the emails Glean analyzed. This view counts each email once, even when it contains several Work Items.")+
    stats([["Emails available",data.count],["Protected content withheld",data.withheld]])+
    '<div class=panel>'+searchBar("Subject or sender")+table(["Received","Sender","Subject","Processing","Work Items","Source"],
    data.items.map(m=>tr([show(date(m.received_at)),show(m.sender_label,"Withheld or unavailable"),
      show(m.subject,m.content_status==="withheld"?"Protected email":"Source details withheld"),
      badge(m.content_status==="withheld"?"Withheld":"Analyzed",m.content_status==="withheld"?"warn":"")+
        '<div class=sub>Result v'+show(m.revision)+'</div>',
      m.work_items.map(i=>workButton(i.work_id,i.work_id)+'<div class=sub>'+show(i.request_type)+' · '+show(i.primary_application)+'</div>').join("")||"—",
      source(m.source_link)])))+pager(data.total,"matching emails")+"</div>";
}
const source = link => link?'<a href="'+escape(link)+'" target="_blank" rel="noopener noreferrer">Open email</a>':"Unavailable";
function routeSummary(route) {
  if (route.policy==="application") {
    return '<strong>'+show(route.basis)+'</strong><div><strong>Recommended To:</strong> '+
      show(route.to.join("; ")||null,"No confirmed address")+'</div>'+
      (route.team?'<div class=sub>'+show(route.team)+'</div>':"");
  }
  return '<div class=sub>Historical routing</div><strong>'+show(route.mode,"Human routing review")+'</strong><div><strong>Recommended To:</strong> '+
    show(route.recommended_dl,"DL needs confirmation")+'</div><div class=sub>'+show(route.team,"Team needs confirmation")+
    ' · '+show(route.basis)+'</div>';
}

const legacyRoutingColumns = [
  ["Application DL","app_dl"],
  ["L2 escalation DL","l2_escalation"],
  ["Routing cluster","cluster"],
  ["Support window","support_window"],
  ["Timeline DL","matched_window_dl","No window-specific DL matched"],
  ["Weekday DL","weekday_dl"],
  ["Weekend DL","weekend_dl"],
  ["On-call DL","on_call_dl"],
  ["Recommended CC","recommended_cc","None"]
];

const shifts = ["APAC","UK","US"];
const shiftContacts = (route, shift, role="shift_smes") => {
  const people = route[role]?.[shift];
  if (!people) return "—";
  return [people.names.join(", "), people.emails.join("; ") || "Email addresses missing", people.source].filter(Boolean).join(" · ");
};
const shiftList = (item, role) => shifts.filter(shift=>item[role]?.[shift])
  .map(shift=>shift+": "+shiftContacts(item,shift,role)).join("; ");
const routingColumns = [
  ["Coverage",route=>route.coverage],
  ["Application DL",route=>route.application_dls?.join("; ")||route.app_dl],
  ...shifts.map(shift=>[shift+" SMEs",route=>shiftContacts(route,shift)]),
  ["SDM routing",route=>shiftList(route,"shift_sdms")||null],
  ["Recommended CC",route=>route.cc?.join("; ")||route.recommended_cc],
  ["L2 escalation DL",route=>route.l2_escalation]
];

function supportRouting(route) {
  const columns = route.policy==="application"?routingColumns:
    legacyRoutingColumns.map(([label,key,fallback])=>[label,value=>value[key]??fallback]);
  return routeSummary(route)+'<dl class=routing-dls>'+columns.map(([label,value])=>
      '<div><dt>'+show(label)+'</dt><dd>'+show(value(route),"—")+'</dd></div>').join("")+'</dl>';
}
function renderQueue(data, needsReview=false) {
  const head = ["Priority","Application","Work Item gist","Work status","Work Item / ticket","Request type",
    "Proposed folder","Recommended action","Affected users / impact","Dependencies / blockers","Confidence",
    "Human review","Overall validation","Request nodes","Last updated","Decision note","Support routing",...routingColumns.map(([label])=>label),"Next step"];
  const rows = data.items.map(i=>tr(needsReview ? [workButton(i.work_id,i.work_id),show(i.title),
    show(i.application_candidates?.join(", ")||i.primary_application),show(ticketText(i)||"None"),
    show(i.confidence===null?null:Math.round(i.confidence*100)+"%"),show(date(i.received_at)),show(i.human_review_reason)]
    : [
    badge(i.priority ?? "Unknown",i.urgent?"red":""),show(i.primary_application),
    "<strong>"+show(i.title)+"</strong><div class=sub>"+show(i.summary)+"</div>",show(i.disposition),
    workButton(i.work_id,i.work_id)+"<div class=sub>"+show(ticketText(i)||"No ticket reference")+"</div>",
    show(i.request_type),show(i.folder??i.folder_status),show(i.recommendation),
    show(i.affected_users)+"<div class=sub>"+show(i.impact)+"</div>",
    show(i.dependencies.map(d=>d.reference+" · "+d.status+(d.blocking?" (blocking)":"")).join("; ")||"None reported"),
    show(i.confidence===null?null:Math.round(i.confidence*100)+"%"),show(i.human_review_reason,"No flag"),badge(i.validation_status),
    show(i.message_count),show(date(i.saved_at)),show(i.decision_note,"Decision note not supplied"),
    routeSummary(i.route),...routingColumns.map(([,value])=>show(value(i.route),"—")),show(i.next_step)
    ]));
  return title(needsReview?"Needs Review":"Operations Queue",needsReview?
    "Resolve ambiguous applications, ticket matches, and routing recommendations.":"One row per Work Item. Open a Work Item to review its fields. Saved field statuses appear in Feedback & AI Quality.")+
    stats([["Work Items",data.counts.work_items],["Emails reviewed",data.counts.messages],
      ["Needs human review",data.counts.needs_review],["Urgent",data.counts.urgent]])+
    '<div class=panel>'+searchBar("Application, ticket or title",data.applications)+
    '<div class="'+(needsReview?"":"output-register")+'">'+table(needsReview?
      ["Work Item","Issue","Candidate applications","Ticket references","Confidence","Received","Review reason"]:head,rows)+
    '</div>'+pager(data.total,"matching Work Items")+'</div>';
}
function breakdown(label, values) {
  const pairs=Object.entries(values??{}).sort((a,b)=>b[1]-a[1]);
  const size=pairs[0]?.[1]||1;
  return '<section class="panel pad"><h2>'+show(label)+'</h2>'+
    (pairs.map(([name,count])=>'<div class=bar-row><span>'+show(name)+'</span><progress aria-label="'+escape(name)+
      '" value="'+count+'" max="'+size+'"></progress><span>'+count+'</span></div>').join("")||'<p class=sub>No data yet.</p>')+'</section>';
}
function renderDashboard(d) {
  return title("Executive Dashboard","Demand, operational risk, and processing health for the authorized workspace.")+
    stats([["Emails reviewed",d.emails],["Work Items",d.work_items],["Urgent",d.urgent],["Needs review",d.needs_review],
      ["Open blockers",d.blocking],["Ready for closure review",d.closure_ready],["Protected emails withheld",d.withheld]])+
    '<div class=report-grid>'+[
      ["Demand by application",d.breakdowns.primary_application],["Demand by request type",d.breakdowns.request_type],
      ["Priority profile",d.breakdowns.priority],["Work disposition",d.breakdowns.disposition],
      ["Intake signals",d.breakdowns.intake_signal],["Run health",d.runs]
    ].map(([label,values])=>breakdown(label,values)).join("")+'</div>';
}
function renderReviewPicker(data) {
  if(!data) return "";
  return '<section class=panel><div class=pad><h2>Work Item feedback</h2><p class=sub>See saved field verdicts, corrections, and notes. Submit reviews in the Operations Queue.</p></div>'+
    '<form id=feedback-search class=toolbar><label>Find a Work Item<input name=query placeholder="Title, application or Work Item ID" value="'+
    escape(feedbackQuery)+'"></label><button class=btn>Search</button></form>'+
    table(["Work Item","Application","Overall validation","Field feedback"],data.items.map(i=>tr([
      show(i.title)+'<div class=sub>'+show(i.work_id)+'</div>',show(i.primary_application),badge(i.validation_status),
      '<button class="btn secondary" data-feedback="'+escape(i.work_id)+'">View field feedback</button>'
    ])))+'</section>';
}
function renderQuality(data, register, reviewItems) {
  if (!data) return title("Feedback & AI Quality","View feedback for your assigned applications.")+
    renderReviewPicker(reviewItems);
  const byField={};
  for(const row of data) (byField[row.field]??={})[row.verdict]=row.count;
  const total=data.reduce((n,row)=>n+row.count,0);
  const correct=data.filter(row=>row.verdict==="Correct").reduce((n,row)=>n+row.count,0);
  const pct=(a,b)=>b?Math.round(a/b*100)+"%":"—";
  return title("Feedback & AI Quality","Field agreement from recorded human reviews.")+
    stats([["Reviews recorded",total],["Correct verdicts",correct],["Field agreement",pct(correct,total)]])+
    renderReviewPicker(reviewItems)+
    '<section class=panel><div class=pad><h2>Agreement by field</h2></div>'+
    table(["Field","Correct","Partially correct","Incorrect","Not enough evidence","Agreement"],Object.entries(byField).map(([field,v])=>
      tr([show(field.replaceAll("_"," ")),show(v.Correct??0),show(v["Partially Correct"]??0),show(v.Incorrect??0),
        show(v["Not Enough Evidence"]??0),pct(v.Correct??0,Object.values(v).reduce((a,b)=>a+b,0))])))+'</section>'+
    (register?'<section class=panel><div class=pad><h2>Review trend</h2></div>'+
      table(["Date","Verdict","Count"],register.trend.map(d=>tr([show(d.day),badge(d.verdict),show(d.count)])))+'</section>'+
      '<section class=panel><div class=pad><h2>Feedback register</h2></div>'+
      table(["Email / version","Field","Verdict","Original","Correction","Notes","Reviewer / date"],register.entries.map(f=>tr([
        show(f.message_id)+" · v"+show(f.result_revision),show(f.field),badge(f.verdict),show(display(JSON.parse(f.original_value))),
        show(f.corrected_value,"—"),show(f.notes||"—"),show(f.actor)+" · "+show(date(f.created_at))
      ])))+'</section>':"");
}
function renderRuns(data) {
  return title("Glean runs","Delivery state and review coverage reported by Glean.")+ '<div class=panel>'+
    table(["Run","State","Updated","Coverage or reason"],data.map(row=>{
      const report=JSON.parse(row.summary), coverage=report.coverage;
      return tr([show(report.run_id??row.run_id),badge(row.state,row.state==="Available"?"":"warn"),show(date(row.updated_at)),
        show(coverage ? coverage.scope+" · "+coverage.reviewed+" reviewed · more: "+coverage.more+
          (coverage.from_time ? " · "+date(coverage.from_time)+" to "+date(coverage.to_time) : "")
          : report.reason ?? "Not supplied for this run")]);
    }))+"</div>";
}
function renderTemplateSetup(data) {
  return '<section class="panel pad"><details id=template-setup><summary><strong>Quick Setup · Excel template</strong></summary>'+
    '<p>Rename headings to match your team’s terminology. Leave a heading blank to restore its default.</p>'+
    '<form id=settings-template data-revision="'+show(data.revision)+'">'+
    Object.entries(data.template_layout).map(([sheet,columns])=>
      '<fieldset class=template-sheet><legend>'+show(sheet)+'</legend><div class=template-columns>'+
      columns.map(column=>'<label>'+show(column.default)+'<input data-sheet="'+escape(sheet)+
        '" value="'+escape(column.label)+'" placeholder="'+escape(column.default)+'" maxlength=60></label>').join("")+
      '</div></fieldset>').join("")+
    '<div class=form-row><button class=btn>Save template headings</button>'+
    '<button type=button class="btn secondary" data-template-defaults>Restore default headings</button></div></form></details></section>';
}
const entryFields = [["team","Assignment group"],["aliases","Aliases (separate with semicolons)"],["folder","Outlook folder"],
    ["app_dl","Application DL"],["l2_escalation","L2 escalation DL"]];
function renderEntries(data) {
  const entries = Object.entries(data.editable_config.apps).sort(([a],[b])=>a.localeCompare(b));
  return '<section class="panel pad"><h2>Manage entries</h2>'+
    ["Onshore","Offshore"].map(coverage=>{
      const rows=entries.filter(([,app])=>app.coverage===coverage);
      return '<details><summary><strong>'+coverage+' applications</strong> · '+rows.length+'</summary><div class=output-register>'+
        table(["Application","Assignment group","Application DL",...shifts.map(shift=>shift+" SMEs"),"Application SDMs"], rows.map(([name,app])=>
          tr([show(name),show(app.team,"—"),show([...app.routing_dls,...app.access_request_dls.map(dl=>dl+" (access requests only)")].join("; ")||app.app_dl,"—"),
            ...shifts.map(shift=>show(shiftContacts(app,shift))),show(shiftList(app,"shift_sdms")||null,"—")])))+'</div></details>';
    }).join("")+
    '<details><summary><strong>Add or delete application</strong></summary><div class=template-columns>'+
    '<form class="panel pad entry-add"><h3>Add application</h3>'+
    '<label>Name<input name=name required maxlength=120></label>'+
    '<label>Coverage<select name=coverage required><option>Onshore</option><option>Offshore</option></select></label>'+
    entryFields.map(([field,caption])=>'<label>'+show(caption)+'<input name="'+field+'" maxlength=254></label>').join("")+
    shifts.map(shift=>'<fieldset class=template-sheet data-shift="'+shift+'"><legend>'+shift+'</legend>'+
      [["sme","SME"],["sdm","SDM"]].map(([role,label])=>'<label>'+label+' names<input name="'+shift+'_'+role+'_names" placeholder="Separate with semicolons"></label>'+
      '<label>'+label+' email addresses<input name="'+shift+'_'+role+'_emails" placeholder="Separate with semicolons"></label>').join("")+
      '</fieldset>').join("")+
    '<p><button class=btn>Preview addition</button></p></form>'+
    '<form class="panel pad entry-delete"><h3>Delete application</h3>'+
    '<label>Application<select name=name required><option value="">Select a saved entry</option>'+
    entries.map(([name])=>'<option>'+show(name)+'</option>').join("")+
    '</select></label><p><button class="btn secondary">Preview deletion</button></p></form></div></details></section>';
}
function previewEntry(form, values) {
  const config = structuredClone(settingsSnapshot.editable_config);
  const entries = config.apps;
  const name = values.name.trim();
  const add = form.matches(".entry-add");
  if (!name) throw new Error("Enter a name.");
  if (add && Object.keys(entries).some(key=>key.toLowerCase()===name.toLowerCase())) {
    throw new Error("That entry already exists. Use the workbook to update it.");
  }
  if (!add && !Object.hasOwn(entries,name)) throw new Error("Choose a saved entry.");
  if (add) {
    const entry = Object.fromEntries(entryFields.map(([key])=>[key,values[key].trim()||null]));
    const split = value => (value||"").split(/[;,]+/).map(item=>item.trim()).filter(Boolean);
    entry.aliases=split(entry.aliases);
    entry.coverage=values.coverage;
    const mapped = role => Object.fromEntries(shifts.map(shift=>[shift,
      {names:split(values[shift+"_"+role+"_names"]),emails:split(values[shift+"_"+role+"_emails"])}])
      .filter(([,group])=>group.names.length||group.emails.length));
    entry.shift_smes=mapped("sme");
    entry.shift_sdms=mapped("sdm");
    entry.routing_dls=entry.app_dl?[entry.app_dl]:[];
    config.routing_mode="application";
    Object.defineProperty(entries,name,{value:entry,enumerable:true,configurable:true,writable:true});
  } else delete entries[name];
  config.expected_revision = settingsSnapshot.revision;
  const change = {name,kind:add?"Added":"Deleted",fields:add?Object.keys(entries[name]).filter(
    key=>entries[name][key]!==null && (!Array.isArray(entries[name][key])||entries[name][key].length)):[]};
  document.querySelector("#settings-upload").settingsDraft = config;
  const preview = document.querySelector("#settings-preview");
  preview.innerHTML = renderSettingsPreview({configuration:config, applications:[change],
    clusters:[], migrates_routing:config.routing_mode!==settingsSnapshot.editable_config.routing_mode});
  preview.scrollIntoView({block:"nearest"});
}

function renderSettings(data) {
  settingsSnapshot = data;
  return title("Configuration","Manage application routing and the verified ServiceNow correspondence address using Excel.")+
    '<section class="panel pad"><h2>Excel configuration</h2><p class=sub>Active configuration: version '+show(data.revision)+'</p>'+
    '<p>Use Onshore Application and Offshore Application to map DLs, shift SMEs and application-specific SDMs. Set shared APAC, UK and US contacts on SDM Defaults. A mapped support shift uses its default SDM when the application has no SDM for that shift.</p>'+
    '<p>Use <strong>Upsert</strong> to add or update an entry and <strong>Delete</strong> to remove it. Preview changes before saving.</p>'+
    '<a class="btn secondary" href="/api/v1/settings/workbook/template?layout=applications">Download blank template</a> ' +
    '<a class="btn secondary" href="/api/v1/settings/workbook/template?layout=applications&amp;prefill=true">Download current mappings</a>'+
    '<form id=settings-upload class=toolbar data-revision="'+show(data.revision)+'">'+
    '<label>Completed Excel workbook<input type=file name=workbook accept=".xlsx" required></label>'+
    '<button class=btn>Preview changes</button></form>'+
    '<div id=settings-preview aria-live=polite></div></section>'+
    '<section class="panel pad"><details><summary><strong>SDM defaults</strong></summary>'+
    table(["Support shift","Default SDM"],shifts.map(shift=>
      tr([show(shift),show(shiftContacts({sdm_defaults:data.editable_config.sdm_defaults},shift,"sdm_defaults"))])))+
    '</details></section>'+renderEntries(data)+
    '<section class="panel pad"><details><summary><strong>Reference sheets</strong></summary>'+
    (Object.entries(data.editable_config.routing_context).map(([name,rows])=>
      '<p>'+show(name)+' · '+show(rows.length)+' rows</p>').join("")||'<p>No reference sheets uploaded.</p>')+
    '</details></section><section class="panel pad"><details><summary><strong>ServiceNow and legacy configuration</strong></summary>'+
    '<a href="/api/v1/settings/workbook/template?layout=legacy&amp;prefill=true">Download legacy configuration</a></details></section>'+
    renderTemplateSetup(data);
}
function renderSettingsPreview(result) {
  const labels = {team:"Owning or weekday team",aliases:"Aliases",timezone:"Time zone",folder:"Outlook folder",
    app_dl:"Application DL",l2_escalation:"L2 escalation DL",weekday_dl:"Weekday DL",weekend_dl:"Weekend DL",
    on_call_dl:"On-call DL",weekend:"Weekend team",on_call:"On-call team",windows:"Support windows",
    coverage:"Onshore or offshore",shift_smes:"Shift SMEs",shift_sdms:"Shift SDMs",
    routing_dls:"Application DLs",access_request_dls:"Access request DLs"};
  const buildRows = (items, values, label) => items.filter(entry=>entry.kind!=="Unchanged").flatMap(entry=>{
    const cells = [show(label),show(entry.name),badge(entry.kind,entry.kind==="Deleted"?"red":"")];
    if (entry.kind==="Deleted") return [tr([...cells,"Entry","Removed from new configuration"])];
    return entry.fields.map(field=>{
      const value = values[entry.name][field];
      const text = field==="windows"?value.map(w=>w.zone+" "+w.start+":00–"+w.end+":00 · "+w.team+
        (w.dl?" · "+w.dl:"")).join("; "):["shift_smes","shift_sdms"].includes(field)?
          shiftList({[field]:value},field):
          Array.isArray(value)?value.join("; "):value;
      return tr([...cells,show(labels[field]),show(text || "Cleared")]);
    });
  });
  const rows = [...buildRows(result.applications,result.configuration.apps,"Application"),
    ...buildRows(result.clusters,result.configuration.routing_clusters??{},"Routing cluster")];
  if(result.servicenow_cc_changed) rows.push(tr(["ServiceNow","Correspondence",badge("Updated"),"Verified CC",
    show(result.configuration.servicenow_cc)]));
  if(result.sdm_defaults_changed) {
    const defaults = result.configuration.sdm_defaults;
    for(const shift of shifts)
      rows.push(tr(["SDM Defaults",shift,badge("Updated"),"Default SDM",
        show(defaults[shift]?shiftContacts({sdm_defaults:defaults},shift,"sdm_defaults"):"Cleared")]));
  }
  const warnings = (result.warnings||[]).map(warning=>'<li>'+show(warning)+'</li>').join("");
  const notices = (warnings?'<ul>'+warnings+'</ul>':"")+
    (result.context_changed?'<p>Reference sheets will be saved with this configuration.</p>':"");
  if(!rows.length && !result.migrates_routing && !result.context_changed) return notices+'<p>No changes to save.</p>';
  const migration = result.migrates_routing
    ? '<p>Review the routing policy change before saving this version.</p>' : "";
  return '<h3>Review changes</h3><p class=sub>Only entries listed in the workbook are changed. Published analysis retains its original configuration version.</p>'+
    migration+notices+(rows.length?table(["Group","Entry","Change","Setting","New value"],rows):"")+
    '<form id=settings-save class=toolbar><button class=btn>Save new configuration version</button></form>';
}
async function uploadSettings(form, file) {
  const preview = document.querySelector("#settings-preview");
  const originalFile = form.elements.workbook.files[0];
  form.settingsDraft = null;
  preview.replaceChildren();
  if (!file?.size || !file.name.toLowerCase().endsWith(".xlsx")) throw new Error("Select a completed .xlsx workbook.");
  if (file.size>2*1024*1024) throw new Error("The workbook must be 2 MB or less.");
  const response = await fetch("/api/v1/settings/workbook/preview?expected_revision="+encodeURIComponent(form.dataset.revision), {
    method:"POST",headers:{"Content-Type":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "X-CSRF-Token":identity.csrf},body:file
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || "Could not read the workbook.");
  if (!form.isConnected) return;
  if(form.elements.workbook.files[0] !== originalFile) return;
  form.settingsDraft = result.configuration;
  preview.innerHTML = renderSettingsPreview(result);
}
async function render() {
  const call = ++pageRequest, current = view;
  for (const button of document.querySelectorAll("nav button")) {
    const active = button.dataset.view === current;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  try {
    const params = new URLSearchParams({query,offset,...(current==="intake"?{}:filters),review:String(current==="review")});
    const getRegister = current==="quality" && identity.roles.some(role=>["admin","operations"].includes(role));
    const domainReview = current==="quality" && identity.roles.includes("domain");
    const [data, register, reviewItems] = await Promise.all([
      domainReview && !getRegister && !identity.roles.includes("leadership") ? null
        : api(routes[current]+(browsable.includes(current)?"?"+params:"")),
      getRegister?api("/feedback/register"):null,
      getRegister||domainReview?api("/work?limit=12&query="+encodeURIComponent(feedbackQuery)):null
    ]);
    if (call!==pageRequest) return;
    if(browsable.includes(current) && document.activeElement?.form?.id==="search") return;
    content.innerHTML = current==="intake" ? renderIntake(data) : current==="work"||current==="review" ? renderQueue(data,current==="review") :
      current==="runs" ? renderRuns(data) : current==="settings" ? renderSettings(data) : current==="quality" ?
      renderQuality(data,register,reviewItems) : current==="dashboard" ? renderDashboard(data) :
      title("Audit","Recent administrative and operational events.")+
      '<a class="btn secondary" href="/api/v1/audit/export">Download audit export</a>'+
      (insightExport?' <a class="btn secondary" href="/api/v1/admin/insights/export">Download insights export</a>':"")+
      (identity.roles.includes("admin")?
      ' <button class="btn secondary" data-retention>Preview retention</button><div id=retention-result aria-live=polite></div>':"")+
      '<div class=panel>'+
      table(["Time","Actor","Event","Reference"],data.map(r=>tr([show(date(r.at_time)),show(r.actor),show(r.kind),show(r.target)])))+"</div>";
  } catch(error) {
    if(call===pageRequest) content.innerHTML=title(labels[current],error.message);
  }
}
const reviewFields = ["request_type","disposition","priority","primary_application","dependent_applications","tickets",
    "impact","route","folder","record_type","recommendation","next_step"];
const fieldLabel = field => {
  const words = field.replaceAll("_"," ");
  return words[0].toUpperCase()+words.slice(1);
};

function latestFieldReviews(entries) {
  const fields = new Map();
  for (const entry of entries) {
    if (!fields.has(entry.field)) fields.set(entry.field,entry);
  }
  return fields;
}

function reviewOriginal(entry) {
  const value = JSON.parse(entry.original_value);
  if (entry.field==="route" && value) {
    const to = value.to?.join("; ") || value.recommended_dl;
    const cc = value.cc?.join("; ") || value.recommended_cc;
    return [value.team, to&&"To: "+to, cc&&"CC: "+cc, value.basis].filter(Boolean).join("\n") || "Unknown";
  }
  if (entry.field==="tickets") return value?.map(ticket=>ticket.reference).join(", ") || "No ticket reference";
  return Array.isArray(value) ? value.join(", ") || "None" : value;
}

function reviewCards(entries, savedId) {
  return '<ul class=saved-review-list>'+entries.map(entry=>
    '<li class=saved-review tabindex="-1" data-review-id="'+escape(entry.id)+'">'+
    '<div class=saved-review-heading><strong>'+show(fieldLabel(entry.field))+'</strong>'+
    badge(entry.verdict,entry.verdict==="Incorrect"?"red":entry.verdict==="Correct"?"":"warn")+
    (entry.id===savedId?'<span class=saved-review-confirmation role=status>Just saved</span>':"")+'</div>'+
    '<dl class=facts>'+fact("Original value",reviewOriginal(entry))+
    (entry.corrected_value!==null?fact("Correction",entry.corrected_value):"")+
    (entry.notes?fact("Notes",entry.notes):"")+'</dl>'+
    '<p class=sub>Result v'+show(entry.result_revision)+' · '+show(entry.actor)+' · '+show(date(entry.created_at))+'</p></li>'
  ).join("")+'</ul>';
}

function savedFieldReviews(data,message,issue,savedId) {
  if (!data.feedback_available) return "";
  const entries = data.feedback.filter(entry=>entry.message_id===message.message_id && entry.issue_id===issue.id);
  const current = [...latestFieldReviews(entries.filter(entry=>entry.result_revision===message.revision)).values()];
  const currentIds = new Set(current.map(entry=>entry.id));
  const earlier = entries.filter(entry=>!currentIds.has(entry.id));
  return '<section class=saved-field-reviews><h3>Reviewed fields'+
    (current.length?' <span class=sub>'+current.length+' of '+reviewFields.length+'</span>':"")+'</h3>'+
    (current.length?reviewCards(current,savedId):'<p class=sub>No field reviews saved for this result version.</p>')+
    (earlier.length?'<details'+(earlier.some(entry=>entry.id===savedId)?' open':'')+
      '><summary>Earlier reviews ('+earlier.length+')</summary>'+reviewCards(earlier,savedId)+'</details>':"")+'</section>';
}

function reviewForm(message, issue) {
  return '<form class=review-form data-message="'+escape(message.message_id)+'" data-revision="'+message.revision+
    '" data-issue="'+escape(issue.id)+'"><h3>Field validation</h3><div class=form-row><label>Field<select name=field>'+
    reviewFields.map(f=>'<option value="'+f+'">'+fieldLabel(f)+"</option>").join("")+
    '</select></label><label>Verdict<select name=verdict>'+
    ["Correct","Partially Correct","Incorrect","Not Enough Evidence"].map(v=>"<option>"+v+"</option>").join("")+
    '</select></label></div><p><label>Corrected value<input name=corrected_value maxlength=600></label></p>'+
    '<p><label>Notes<textarea name=notes rows=2 maxlength=2000></textarea></label></p><button class=btn>Save review</button></form>';
}
function associationForm(message, issue) {
  return '<details><summary>Correct Work Item grouping</summary>'+
    '<form class=association-form data-message="'+escape(message.message_id)+'" data-issue="'+escape(issue.id)+
    '" data-revision="'+show(message.revision)+'" data-work-id="'+escape(issue.work_id)+'">'+
    '<div class=form-row><label>Action<select name=action><option value=split>Split into a new Work Item</option>'+
    '<option value=link>Link to another Work Item</option><option value=reset>Restore Glean grouping</option></select></label>'+
    '<label>Target Work Item ID (link only)<input name=target_work_id placeholder="WI-…"></label></div>'+
    '<p><label>Reason<input name=reason required minlength=3 maxlength=300></label></p>'+
    '<button class=btn>Save grouping</button></form></details>';
}
function detailPanel(data, id, savedId) {
  const canReview = view === "work" || view === "review";
  const first = data.messages[0]?.issues[0];
  return '<div class=detail-head><div><div class=sub>'+show(id)+'</div><h2 id=detail-title>'+show(first?.title)+'</h2></div>'+
    '<button class="btn secondary" data-close>Close</button></div><div class=detail-body>'+
    '<p id=detail-status role=status></p>'+
    '<section class="panel pad"><h2>Decision note</h2><p>'+show(first?.decision_note,"Glean did not supply a decision note.")+
    '</p><p><strong>Recommended action:</strong> '+show(first?.recommendation)+
    '</p><p><strong>Next human step:</strong> '+show(first?.next_step)+'</p><button class=btn data-feedback="'+escape(id)+'">View field feedback</button></section>'+
    '<section class="panel pad"><h2>Work Item correlation</h2><p class=sub>'+data.messages.length+
    ' associated email(s) · newest first</p><ol class=timeline>'+data.messages.map((m,index)=>
      '<li><a href="#message-'+index+'">'+show(m.subject,"Source details withheld")+'</a> · '+show(date(m.received_at))+
      '<div class=sub>'+show(m.sender_label,"Sender unavailable")+' · '+source(m.source_link)+'</div>'+
      list(m.issues.map(i=>i.correlation_reason||"Correlation reason not supplied"))+'</li>').join("")+'</ol></section>'+ (data.refresh_failures?.length ? '<p>'+badge('Refresh failed','warn')+' Showing the last successful result.</p>' : '')+ data.messages.flatMap((message,index)=>message.issues.map((issue,issueIndex)=>{
      const g=issue.guidance;
      const guidance=g.status==="found" ? '<a href="'+escape(g.link)+'" rel="noopener noreferrer" target="_blank">'+show(g.title)+"</a> · "+show(g.next_step)
        : show({unavailable:"Knowledge search unavailable",no_verified_guidance:"No verified guidance found",not_applicable:"Not applicable"}[g.status]);
      const ticketText = issue.tickets.map(t => t.reference+" · "+({email_only:"Email evidence only",verified:"Verified",uncertain:"Uncertain"}[t.verification])+
        " · "+t.source+(t.state?" · "+t.state:"")+(t.assignment?" · "+t.assignment:"")).join("; ");
      return '<article class="panel pad"'+(issueIndex===0?' id=message-'+index:'')+'><h2>'+show(message.subject,"Source details withheld")+'</h2><p class=sub>'+show(date(message.received_at))+
        ' · Result v'+message.revision+' · Agent '+show(message.run.agent_version)+' · Configuration v'+message.run.configuration_revision+
        (message.source_link?' · <a href="'+escape(message.source_link)+'" rel="noopener noreferrer" target="_blank">Open source email</a>':"")+'</p>'+
        '<h3>'+show(issue.recommendation)+'</h3><p>'+show(issue.next_step)+'</p><p>'+show(issue.summary)+'</p>'+
        (issue.human_review_reason ? "<p>"+badge("Human review","warn")+" "+show(issue.human_review_reason)+"</p>":"")+
        '<dl class=facts>'+[
          ["Classification",issue.request_type],["Work status",issue.disposition],["Intake signal",issue.intake_signal],
          ["Priority",issue.priority],["Primary application",issue.primary_application],["Dependent applications",issue.dependent_applications.join(", ")||"None identified"],
          ["Application candidates",issue.application_candidates.join(", ")||"None supplied"],["Affected users",issue.affected_users],
          ["Impact",issue.impact],["Confidence",issue.confidence===null?null:Math.round(issue.confidence*100)+"%"],
          ["Folder recommendation",issue.folder ?? issue.folder_status],["Ticket evidence",ticketText||"None supplied"],
          ["Proposed record type",issue.record_type ?? "Not applicable"],["Catalog item",issue.catalog_item ?? (issue.record_type==="Catalog Request"?"Needs confirmation":"Not applicable")],
          ["Approval requirements",issue.approval_notes],["Lifecycle",issue.lifecycle],
          ["Closure readiness",issue.closure_ready?"Ready for review":"Not established"],["Attachment count",message.attachment_count]
        ].map(([k,v])=>fact(k,v)).join("")+'</dl>'+
        '<h3>Support routing</h3>'+supportRouting(issue.route)+
        (issue.routing_cluster_reason?'<p class=sub>'+show(issue.routing_cluster_reason)+'</p>':"")+'<h3>Evidence and blockers</h3>'+list([...issue.evidence.map(e=>e.field+" · "+e.kind+" · "+e.reason),
          ...issue.missing_facts.map(f=>"Missing: "+f),...issue.dependencies.map(d=>d.reference+" · "+d.status+(d.blocking?" · Blocking":""))])+
        "<h3>Self-service guidance</h3><p>"+guidance+"</p><h3>Suggested communication</h3>"+
        (list([...issue.communication,...issue.clarification_questions])||"<p class=sub>No communication points suggested.</p>")+
        (canReview ? associationForm(message,issue)+(data.feedback_available ?
          reviewForm(message,issue)+savedFieldReviews(data,message,issue,savedId) :
          '<p class=sub>Review storage is unavailable. Try again later.</p>') : '')+'</article>';
    })).join("")+"</div>";
}

function feedbackPanel(data, id) {
  const first = data.messages[0]?.issues[0];
  const sections = data.messages.flatMap(message => message.issues.map(issue => {
    const reviews = latestFieldReviews(data.feedback.filter(entry=>entry.message_id===message.message_id &&
      entry.result_revision===message.revision && entry.issue_id===issue.id));
    return '<section class="panel pad"><h3>'+show(issue.title)+'</h3><p class=sub>'+
      show(message.subject,"Source details withheld")+' · '+show(date(message.received_at))+' · Result v'+show(message.revision)+'</p>'+
      table(["Field","Glean value","Validation","Correction","Notes"],reviewFields.map(field=>{
        const review=reviews.get(field);
        return tr([show(field.replaceAll("_"," ")),show(display(issue[field])),
          badge(review?.verdict ?? (data.feedback_available?"Pending":"Unavailable")),
          show(review?.corrected_value,"—"),show(review?.notes||"—")]);
      }))+'</section>';
  }));
  return '<div class=detail-head><div><div class=sub>Feedback &amp; AI Quality · '+show(id)+
    '</div><h2 id=detail-title>'+show(first?.title)+'</h2></div><button class="btn secondary" data-close>Close</button>'+
    '</div><div class=detail-body><p id=detail-status role=status></p>'+sections.join("")+
    '<section class="panel pad"><h2>Feedback history</h2>'+
    (!data.feedback_available ? "<p>Feedback storage is unavailable.</p>" :
      table(["Result / field","Verdict","Original → correction","Notes / reviewer"],data.feedback.map(f=>tr([
        "v"+f.result_revision+" · "+show(f.field),badge(f.verdict),show(display(JSON.parse(f.original_value)))+
          (f.corrected_value?" → "+show(f.corrected_value):""), show(f.notes)+"<br><span class=sub>"+show(f.actor)+" · "+show(date(f.created_at))+"</span>"
      ]))))+"</section></div>";
}

async function openWork(id, live=false, savedId=null) {
  if (live && dirty && !savedId) {
    const status=document.querySelector("#detail-status");
    if(status) status.textContent="A newer result is available. Finish this review to keep it tied to the version you saw.";
    return;
  }
  const call=++detailRequest;
  if (!live) {activeWork=id;dirty=false;}
  try {
    const data=await api("/work/"+encodeURIComponent(id));
    if (call!==detailRequest || activeWork!==id) return;
    detailContent.innerHTML=view==="quality"?feedbackPanel(data,id):detailPanel(data,id,savedId);
    if (!dialog.open) dialog.showModal();
    if (savedId) {
      const saved = detailContent.querySelector('[data-review-id="'+CSS.escape(savedId)+'"]');
      saved?.focus({preventScroll:true});
      saved?.scrollIntoView({block:"nearest"});
    }
  } catch(error) {toast(error.message);}
}

document.addEventListener("click", event=>{
  const button=event.target.closest("button");
  if(!button) return;
  if(button.dataset.view){view=button.dataset.view;query="";offset=0;filters={application:"",priority:"",disposition:""};render();}
  if(button.dataset.work)openWork(button.dataset.work);
  if(button.dataset.feedback){
    view="quality";
    render();
    openWork(button.dataset.feedback);
  }
  if(button.dataset.close!==undefined)dialog.close();
  if(button.dataset.offset!==undefined){offset=Number(button.dataset.offset);render();}
  if(button.dataset.templateDefaults!==undefined){
    for(const input of button.form.querySelectorAll("[data-sheet]")) input.value=input.placeholder;
  }
  if(button.dataset.retention!==undefined)api("/admin/retention").then(data=>{
    if(view!=="audit")return;
    document.querySelector("#retention-result").innerHTML='<div class="panel pad"><h2>Retention preview</h2>'+
      table(["Record category","Retention days","Eligible rows"],Object.entries(data.counts).map(([key,count])=>
        tr([show(key.replaceAll("_"," ")),show(data.periods_days[key]??"Session expiry"),show(count)])))+'</div>';
  }).catch(error=>toast(error.message));
  if(button.dataset.signout!==undefined)api("/auth/logout","POST",{}).then(()=>location.reload()).catch(e=>toast(e.message));
});
dialog.addEventListener("close",()=>{activeWork=null;dirty=false;detailRequest++;});
document.addEventListener("change",event=>{
  if(event.target.name==="coverage" && event.target.form?.matches(".entry-add")){
    const apac=event.target.form.querySelector("[data-shift=APAC]");
    apac.disabled=apac.hidden=event.target.value==="Offshore";
  }
  const upload = event.target.closest("#settings-upload");
  if(upload){
    upload.settingsDraft = null;
    document.querySelector("#settings-preview").replaceChildren();
  }
});
dialog.addEventListener("input",event=>{if(event.target.closest(".review-form,.association-form"))dirty=true;});
document.addEventListener("submit",async event=>{
  const form=event.target;
  event.preventDefault();
  const values=Object.fromEntries(new FormData(form));
  const submitter=event.submitter;
  if(submitter)submitter.disabled=true;
  try {
    if(form.id==="search"){query=values.query;offset=0;filters={application:values.application??"",priority:values.priority??"",disposition:values.disposition??""};document.activeElement?.blur();await render();}
    if(form.id==="feedback-search"){feedbackQuery=values.query;await render();}
    if(form.id==="settings-template"){
      const headers = {};
      for(const input of form.querySelectorAll("[data-sheet]")) (headers[input.dataset.sheet]??=[]).push(input.value);
      const saved = await api("/settings/workbook/layout","PUT",{expected_revision:Number(form.dataset.revision),headers});
      toast("Template headings saved in configuration version "+saved.revision+".");
      await render();
      const setup = document.querySelector("#template-setup");
      if (setup) setup.open=true;
    }
    if(form.matches(".entry-add,.entry-delete")) previewEntry(form,values);
    if(form.id==="settings-upload") await uploadSettings(form, values.workbook);
    if(form.id==="settings-save"){
      const draft = document.querySelector("#settings-upload")?.settingsDraft;
      if(!draft) throw new Error("Preview the workbook before saving.");
      const saved = await api("/settings","PUT",draft);
      toast("Configuration version "+saved.revision+" saved.");await render();
    }
    if(form.matches(".association-form")){
      const target = values.action==="link" ? values.target_work_id.trim() : null;
      const result = await api("/work/association","POST",{action:values.action,target_work_id:target,
        reason:values.reason,message_id:form.dataset.message,issue_id:form.dataset.issue,
        result_revision:Number(form.dataset.revision),current_work_id:form.dataset.workId});
      await Promise.all([openWork(result.work_id),render()]);
      toast("Work Item grouping saved.");
    }
    if(form.matches(".review-form")){
      const id=form.dataset.requestId ||= crypto.randomUUID();
      const work = activeWork;
      dirty=true;
      await api("/feedback","POST",{...values,id,message_id:form.dataset.message,
        issue_id:form.dataset.issue,revision:Number(form.dataset.revision),corrected_value:values.corrected_value||null});
      if (activeWork===work && dialog.open) {
        await openWork(work,true,id);
        if (activeWork===work) dirty=false;
      }
      toast("Review saved in Mail Buddy.");
      await render();
    }
  } catch(error) {
    toast(error.message);
    const status=document.querySelector("#detail-status");
    if(form.matches(".review-form") && status) status.textContent=error.message;
  }
  finally {if(submitter)submitter.disabled=false;}
});
async function start(){
  try {
    const session=await api("/session");
    identity=session.user;
    insightExport=session.insight_export;
    document.querySelector("#environment").textContent=session.demo?"Local demo · Synthetic data":"App Services · Glean";
    document.querySelector("#identity").innerHTML=show(identity.name)+(session.demo?"":' · <button class="btn secondary" data-signout>Sign out</button>');
    const roles=new Set(identity.roles);
    const canRead=["admin","operations","domain"].some(r=>roles.has(r));
    const access={work:canRead,intake:canRead,review:canRead,dashboard:["admin","operations","leadership"].some(r=>roles.has(r)),runs:["admin","operations","audit"].some(r=>roles.has(r)),
      quality:["admin","operations","leadership","domain"].some(r=>roles.has(r)),settings:roles.has("admin"),
      audit:roles.has("admin")||roles.has("audit")};
    for(const button of document.querySelectorAll("nav button")) button.hidden=!access[button.dataset.view];
    if(!canRead)view=roles.has("audit")?"audit":"dashboard";
    const tools = document.querySelector("#workspace-tools");
    const available = [...tools.querySelectorAll("button")].filter(button=>!button.hidden);
    tools.hidden = !available.length;
    tools.open = available.some(button=>button.dataset.view===view);
    await render();
    if(canRead){
      stream=new EventSource("/api/v1/events");
      stream.addEventListener("refresh",()=>{
        if(browsable.includes(view)||view==="runs"||view==="dashboard")render();
        if(activeWork)openWork(activeWork,true);
      });
    }
  } catch(error){content.innerHTML=title("Mail Buddy",error.message)+'<a class=btn href="/auth/login">Enterprise sign in</a>';}
}
start();
