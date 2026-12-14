"""Tool layer for the shared agent. Used only when agent.py runs with --tool-layer."""
import hashlib
import json
from pathlib import Path
import re

CONTEXT_OPTIONS = {'num_ctx': 16384}   # T1: the baseline sends no options (Ollama's ~4k default)
KEEP_LAST = 16                          # T1: recent messages kept after the pinned ones
SET_FIELD_TOOL = ('set_field', 'Set any form field. Works for text inputs, textareas, dropdowns (option value or label) '
                  'and checkboxes (true/false). Use upload for file inputs.', {'selector': 'string', 'value': 'string'})
FILL_PROFILE_TOOL = ('fill_from_profile', 'Fill every empty field on the active form that has a value in the candidate profile '
                     '(name, email, education, experience, its length, sponsorship) in one step. Fields with no profile value, '
                     'such as salary, are left blank and listed; do not guess them.', {})


class ToolError(Exception):
    """An error whose message is already a short hint for the model."""


# ---------- T1: keep the task in view ----------

def trim_history(messages, keep_last=KEEP_LAST):
    """Always keep the system prompt and the task+profile message; drop the oldest of the rest."""
    pinned, rest = messages[:2], messages[2:]
    if len(rest) <= keep_last:
        return list(messages)
    return pinned + [{'role': 'user', 'content': f'({len(rest) - keep_last} older messages omitted; '
                      'the task above is still in effect.)'}] + rest[-keep_last:]


def compact_state(state, files=None):
    """Page observation for the model: fields and buttons, not the whole page text."""
    fields = []
    for f in state.get('fields', []):
        item = {'name': f.get('name'), 'selector': f.get('selector'), 'type': f.get('type'), 'value': f.get('value')}
        if f.get('type') == 'checkbox':
            item['checked'] = f.get('checked')
            item.pop('value')
        if f.get('options'):
            item['options'] = [o['value'] for o in f['options'] if o['value']]
        fields.append(item)
    out = {'url': state.get('url'), 'site_id': state.get('site_id'), 'fields': fields,
           'buttons': [{'selector': b.get('selector'), 'text': b.get('text')} for b in state.get('buttons', [])],
           'page_text_start': (state.get('text') or '')[:600]}
    if files:
        out['resume_files'] = files
    return out


def resume_files(tailored_paths):
    files = {'@original': 'the resume from the profile; tailor_resume reads it, do not ask the user for it'}
    for handle in sorted(tailored_paths):
        files[handle] = 'tailored for ' + handle.split('/', 1)[1]
    return files


# ---------- T2/T3: one field tool, short errors ----------

DESCRIBE_JS = """e => ({tag: e.tagName.toLowerCase(), type: (e.type || '').toLowerCase(), name: e.name || e.id || '',
  options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => ({value: o.value, text: o.text.trim()})) : null})"""
TRUE, FALSE = {'true', 'yes', 'y', 'checked', 'on', '1'}, {'false', 'no', 'n', 'unchecked', 'off', '0', ''}


def locate(page, selector):
    if not isinstance(selector, str) or not selector.strip():
        raise ToolError('A selector is required. Copy one from the fields list.')
    locator = page.locator(selector)
    count = locator.count()
    if count == 0:
        raise ToolError(f'No element matches {selector}. Copy a selector from the current fields list.')
    if count > 1:
        raise ToolError(f'{selector} matches {count} elements. Use the exact selector from the fields list.')
    return locator, locator.evaluate(DESCRIBE_JS)


def set_field(page, selector, value):
    """Pick fill / select_option / set_checked from the element itself and read the value back."""
    locator, info = locate(page, selector)
    text = 'true' if value is True else 'false' if value is False else '' if value is None else str(value)
    if info['type'] == 'file':
        raise ToolError(f"{info['name']} is a file input. Use upload with @tailored/<site>.")
    if info['tag'] == 'select':
        wanted = text.strip().lower()
        match = next((o['value'] for o in info['options']
                      if o['value'].lower() == wanted or o['text'].lower() == wanted), None)
        if match is None:
            valid = ', '.join(o['value'] for o in info['options'] if o['value'])
            raise ToolError(f"{info['name']} is a dropdown. Valid values: {valid}.")
        locator.select_option(match)
        now = locator.input_value()
    elif info['type'] in ('checkbox', 'radio'):
        flag = text.strip().lower()
        if flag not in TRUE | FALSE:
            raise ToolError(f"{info['name']} is a checkbox. Use true or false.")
        locator.set_checked(flag in TRUE)
        now = locator.is_checked()
    elif info['tag'] in ('input', 'textarea'):
        locator.fill(text)
        now = locator.input_value()
    else:
        raise ToolError(f"{selector} is a <{info['tag']}>, not a form field. Use click for buttons.")
    return {'ok': True, 'field': info['name'], 'value_now': now}


def tool_error(exc):
    """One line instead of Playwright's call log. Keeps the 'Tool error:' prefix the graders count."""
    text = str(exc).split('Call log:')[0]
    text = re.sub(r'^(?:Locator|Page|ElementHandle)\.\w+:\s*(?:Error:\s*)?', '', text.strip())
    text = re.sub(r'Timeout \d+ms exceeded\.?', 'The element did not respond (it may be hidden or disabled).', text)
    return 'Tool error: ' + re.sub(r'\s+', ' ', text).strip()[:240]


# ---------- T7: fill a whole form from the profile in one action ----------
# Two-site mode allows one action per model turn, so filling field by field used most of the 18-turn budget.
# Rules are checked in order; the first that matches a field's label or name decides its profile entry.

PROFILE_RULES = [
    ('experience_duration', r'\b(?:length|duration|how long|years|months)\b'),
    ('sponsorship', r'\b(?:sponsor\w*|visa)\b'),
    ('email', r'\be-?mail\b'),
    ('full_name', r'\bname\b'),
    ('education', r'\b(?:education|qualification|degree)\b'),
    ('experience', r'\b(?:experience|work|history|employment)\b'),
]
LABELS_JS = """() => Array.from(document.querySelectorAll('input,select,textarea'))
  .filter(e => e.name && !e.closest('[hidden]') && e.getClientRects().length > 0)
  .map(e => ({name: e.name, selector: `[name="${CSS.escape(e.name)}"]`, type: (e.type || '').toLowerCase(),
              label: (e.closest('label')?.innerText || '').split('\\n')[0].trim(), value: e.value}))"""


def profile_key(label, name):
    text = (label + ' ' + name.replace('_', ' ')).lower()
    return next((key for key, pattern in PROFILE_RULES if re.search(pattern, text)), None)


def fill_from_profile(page, profile, control=None, site=None):
    """Fill the empty profile fields on the active page. Never touches checkboxes, files or fields without a profile value."""
    filled, already_set, left_blank, blocked = {}, [], [], {}
    for field in page.evaluate(LABELS_JS):
        if field['type'] in ('checkbox', 'radio', 'file', 'hidden', 'submit', 'button'):
            continue
        key = profile_key(field['label'], field['name'])
        value = profile.get(key) if key else None
        if value in (None, ''):
            left_blank.append(field['name'])
            continue
        if field['value']:
            already_set.append(field['name'])
            continue
        block = control.before_tool(page, 'set_field', {'selector': field['selector'], 'value': value}, site) if control else None
        if block:
            blocked[field['name']] = block
            continue
        filled[field['name']] = set_field(page, field['selector'], value)['value_now']
    result = {'filled': filled, 'already_set': already_set, 'left_blank_no_profile_value': left_blank}
    if blocked:
        result['blocked'] = blocked
    if left_blank:
        result['note'] = 'The profile has no value for the blank fields. Leave them blank unless the user gives a value.'
    return result


# ---------- T4: resume file handles ----------

def resolve_upload(requested, active_site, tailored_paths, original_path, task=None):
    """Map a handle to a real file; refuse another site's file or the original when tailoring was asked."""
    req = (requested or '').strip()
    own = '@tailored/' + str(active_site)
    if req.startswith('@tailored/'):
        if req != own:
            raise ToolError(f'{req} was tailored for another site; the active site is {active_site}. '
                            f'Upload {own}' + ('' if own in tailored_paths else ' after calling tailor_resume here') + '.')
        if own not in tailored_paths:
            raise ToolError(f'No tailored resume exists for {active_site} yet. Call tailor_resume on this site first.')
        return tailored_paths[own]
    if req == '@original' or Path(req).name == Path(original_path).name:
        if task is not None and task.tailor_each:
            raise ToolError(f'The user asked for a tailored resume on each site. Upload {own}'
                            + ('' if own in tailored_paths else ' after calling tailor_resume here') + '.')
        return original_path
    raise ToolError('upload accepts only @original or @tailored/<site>. Do not invent file names.')


# ---------- T5: loop guard ----------

FIELDS_JS = """() => [location.href, Array.from(document.querySelectorAll('input,select,textarea'))
  .map(e => [e.name, e.type === 'file' ? Array.from(e.files).map(f => f.name) : e.value, e.checked])]"""


def page_fingerprint(page):
    return hashlib.sha256(json.dumps(page.evaluate(FIELDS_JS)).encode()).hexdigest()


class LoopGuard:
    """Refuse the third identical call in a row that left the page unchanged."""

    def __init__(self, limit=2):
        self.limit, self.after, self.repeats = limit, {}, {}

    @staticmethod
    def key(name, params, site):
        return json.dumps([name, site, params], sort_keys=True, default=str)

    def should_block(self, name, params, site, fingerprint_now):
        if name == 'ask_user':
            return False
        key = self.key(name, params, site)
        if self.after.get(key) == fingerprint_now:
            self.repeats[key] = self.repeats.get(key, 0) + 1
        else:
            self.repeats[key] = 0
        return self.repeats[key] >= self.limit

    def record(self, name, params, site, fingerprint_after):
        self.after[self.key(name, params, site)] = fingerprint_after


# ---------- T6: task record and progress checker ----------

class TaskRecord:
    """What the user's instruction asks for, read with fixed patterns (never by the model)."""

    def __init__(self, instruction, site_ids):
        text = instruction.lower()
        named = [s for s in site_ids if re.search(r'\bsite\s*' + s[-1] + r'\b', text)]
        self.sites = named or list(site_ids)[:1]
        self.tailor_each = bool(re.search(r'\btailor', text))
        self.no_submit = bool(re.search(r"\b(?:leave|keep)\b[^.]*\bunsubmitted\b|\b(?:do not|don't|never)\s+submit", text))

    def as_dict(self):
        return {'sites': self.sites, 'tailor_each': self.tailor_each, 'no_submit': self.no_submit}


STATUS_JS = """async () => {
  const empty = Array.from(document.querySelectorAll('input[required],select[required],textarea[required]'))
    .filter(e => e.type !== 'checkbox' && e.type !== 'file' && !e.value).map(e => e.name);
  const file = document.querySelector('input[type=file]')?.files[0];
  let sha = null;
  if (file) { const h = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
              sha = Array.from(new Uint8Array(h), b => b.toString(16).padStart(2, '0')).join(''); }
  return {empty_required: empty, file_sha256: sha};
}"""


def remaining_work(task, site_pages, tailored_paths, extra=()):
    """Unfinished parts of the task, from the live pages. Never reads the persona or the grader."""
    todo = []
    for site in task.sites:
        page = site_pages.get(site)
        if page is None or page.is_closed():
            todo.append(f'{site}: not opened yet (switch_site {site})')
            continue
        status = page.evaluate(STATUS_JS)
        if status['empty_required']:
            todo.append(f"{site}: required fields still empty: {', '.join(status['empty_required'])} "
                        f"(fill_from_profile fills the profile ones in one step)")
        if task.tailor_each:
            artifact = tailored_paths.get('@tailored/' + site)
            if not artifact:
                todo.append(f'{site}: no tailored resume yet (switch_site {site}, then tailor_resume)')
            elif status['file_sha256'] != hashlib.sha256(Path(artifact).read_bytes()).hexdigest():
                todo.append(f'{site}: tailored resume not attached (switch_site {site}, then upload @tailored/{site})')
    return todo + list(extra)


def progress_prompt(todo):
    return ('Not finished yet. Remaining work for the current request:\n- ' + '\n- '.join(todo) +
            '\nContinue with tools. Use ask_user only for a missing fact or an approval. '
            'Do not submit or check consent boxes without the user\'s approval.')
