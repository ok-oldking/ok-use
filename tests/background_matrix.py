"""Opt-in Windows integration matrix: ok-use must operate apps in the background and never activate them.

Run (from the repo, with the project's Python):
    python tests/background_matrix.py                 # everything
    python tests/background_matrix.py --list
    python tests/background_matrix.py --only winforms,wpf,chrome-fixture
    python tests/background_matrix.py --skip-web --skip-im

It puts a sentinel window of its own in front (it plays the user's app), launches each target without
activating it where the app allows, and runs ok-use against the covered target. For every step it records
whether any window of the target (or a popup it owns, or a window of a target process) became the real
foreground window at any moment. That is always a failure. An action that ok-use refuses because it has no
verified background path is reported as UNSUPPORTED; a step that claims success but did not change the app
is a FAILURE.

Real apps and sites:
- Browsers run with throwaway profiles, never the user's. Pages on public sites are filled in but never
  submitted. The user's own browser is only read.
- QQ and WeChat use the signed-in clients that are already running. The test only switches their navigation
  tabs, types into and clears their search box, and takes screenshots. It never touches a chat input, never
  sends anything, and prints no chat content.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
if '--installed' not in sys.argv:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ok_use import win32 as w  # noqa: E402
from ok_use.client import connect, ToolError  # noqa: E402
from foreground import ForegroundEvents, Sentinel, StepFailed, Target, Unsupported  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / 'fixtures'
UNSUPPORTED = ('would bring its window to the front', 'no verified background', 'no background selection path',
               'exposes no selection state', 'could not focus the combo box', 'did not apply the requested',
               'has no verified background selection path')


class Ctx:
    def __init__(self, ok, observer, sentinel, verbose=False):
        self.ok, self.observer, self.sentinel, self.verbose = ok, observer, sentinel, verbose
        self.pool = ThreadPoolExecutor(max_workers=1)  # ok-use's client runs asyncio: keep it off Playwright's loop
        self.steps = []
        self.target = Target()
        self.cleanups = []

    # -- ok-use ---------------------------------------------------------------------------
    def call(self, method, **kwargs):
        return self.pool.submit(getattr(self.ok, method), **kwargs).result()

    def elements(self, window, name=None, role=None, **kw):
        return self.call('find_elements', window=window, name=name, role=role, include_offscreen=True,
                         max_results=200, **kw)['elements']

    def element(self, window, name, role=None, exact=True, index=None):
        if name.startswith('id='):  # an unnamed field, by its automation id (the HTML id in browsers)
            found = [line for line in self.elements(window, role=role) if f' {name} ' in line]
        else:
            found = self.elements(window, name=name, role=role)
            if exact:
                found = [line for line in found if f'"{name}"' in line]
        if index is not None and len(found) > index:
            return found[index].split()[0]
        if len(found) != 1:
            raise StepFailed(f'expected one {role or "element"} named {name!r}, found {len(found)}: {found[:4]}')
        return found[0].split()[0]

    @staticmethod
    def value_of(line: str):
        m = re.search(r'value="((?:[^"\\]|\\.)*)"', line)
        return m.group(1) if m else None

    # -- steps ----------------------------------------------------------------------------
    def step(self, label, fn, allow_unsupported=False):
        """Run one step and record its outcome and any activation of the target during it."""
        t0 = time.perf_counter()
        outcome, detail = 'PASS', ''
        try:
            detail = fn() or ''
        except ToolError as e:
            msg = str(e)
            if allow_unsupported and any(s in msg for s in UNSUPPORTED):
                outcome, detail = 'UNSUPPORTED', msg[:160]
            else:
                outcome, detail = 'FAIL', msg[:240]
        except Unsupported as e:
            outcome, detail = 'UNSUPPORTED', str(e)[:160]
        except (StepFailed, AssertionError) as e:
            outcome, detail = 'FAIL', str(e)[:240]
        except Exception as e:  # noqa: BLE001
            outcome, detail = 'FAIL', f'{type(e).__name__}: {e}'[:240]
            if self.verbose:
                traceback.print_exc()
        time.sleep(.25)  # activation can lag the call that caused it
        stolen = [h for h in self.observer.foregrounds_since(t0) if self.target.owns(h)]
        if stolen:
            outcome = 'FAIL'
            detail = (f'ACTIVATED target window {stolen[0]} ({w.class_name(stolen[0])}) during the step; '
                      + str(detail))[:300]
        self.steps.append((label, outcome, str(detail)))
        if self.verbose:
            print(f'    {outcome:11} {label}  {str(detail)[:120]}', flush=True)
        if w.foreground_window() != self.sentinel.hwnd:  # put the stand-in user app back for the next step
            self.sentinel.take_foreground()
        return outcome

    def act(self, window, name, role, action, value=None, *, allow_unsupported=False, check=None,
            label=None, exact=True, index=None):
        def run():
            eid = self.element(window, name, role, exact=exact, index=index)
            result = self.call('element_action', element=eid, action=action, value=value)
            if result.get('foreground_restored'):
                raise StepFailed('ok-use had to restore the foreground')
            if check:
                time.sleep(.2)
                check()
            return result.get('via', '')
        return self.step(label or f'{action} {role} {name!r}' + (f' = {value!r}' if value is not None else ''),
                         run, allow_unsupported)

    def expect_value(self, window, name, role, expected, exact=True):
        def check():
            eid = self.element(window, name, role, exact=exact)
            got = self.call('element_text', element=eid)['text']
            norm = got.replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
            if expected == '' and norm == name:  # an empty field reports its placeholder (Qt: WeChat)
                return
            if norm != expected.replace('\r\n', '\n'):
                raise StepFailed(f'{name!r} text is {got[:80]!r}, expected {expected!r}')
        return check

    def expect_selected(self, window, name, role):
        def check():
            lines = [line for line in self.elements(window, name=name, role=role) if f'"{name}"' in line]
            if not any(' selected' in line for line in lines):
                raise StepFailed(f'{name!r} is not selected: {lines[:2]}')
        return check

    def expect_text(self, window, needle):
        def check():
            text = self.call('element_text', window=window, max_chars=20000)['text']
            if needle not in text:
                raise StepFailed(f'{needle!r} not found in the window text')
        return check


# -- launching ---------------------------------------------------------------------------------
def popen_noactivate(args, **kw):
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 4  # SW_SHOWNOACTIVATE
    return subprocess.Popen(args, startupinfo=si, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


def wait_window(match, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h in w.enum_windows():
            try:
                if match(h):
                    return h
            except Exception:  # noqa: BLE001
                pass
        time.sleep(.2)
    return 0


def by_title(text, cls=None):
    return lambda h: text in w.window_text(h) and (cls is None or w.class_name(h) == cls)


def close_window(hwnd):
    if hwnd and w.is_window(hwnd):
        w.post(hwnd, 0x0010)  # WM_CLOSE


# -- desktop scenarios --------------------------------------------------------------------------
def scenario_winforms(ctx):
    proc = popen_noactivate(['powershell', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File',
                             str(FIXTURES / 'winforms_fixture.ps1')])
    ctx.cleanups.append(proc.kill)
    hwnd = wait_window(by_title('ok-use WinForms fixture'))
    assert hwnd, 'WinForms fixture did not open'
    ctx.target = Target([hwnd], [proc.pid, w.window_pid(hwnd)[0]])
    ctx.sentinel.take_foreground()
    ctx.act(hwnd, 'Name', 'edit', 'set_value', 'Ada 王', check=ctx.expect_value(hwnd, 'Name', 'edit', 'Ada 王'))
    ctx.act(hwnd, 'Notes', 'edit', 'set_value', 'First line\r\nSecond line',
            check=ctx.expect_value(hwnd, 'Notes', 'edit', 'First line\nSecond line'))
    ctx.act(hwnd, 'Country', 'combobox', 'select', 'Norway',
            check=ctx.expect_value(hwnd, 'Country', 'combobox', 'Norway'))
    ctx.act(hwnd, 'Banana', 'listitem', 'select', check=ctx.expect_selected(hwnd, 'Banana', 'listitem'))
    ctx.act(hwnd, 'Enabled', 'checkbox', 'toggle')
    ctx.act(hwnd, 'Submit test', 'button', 'invoke', check=ctx.expect_text(hwnd, 'Submissions: 1'))
    popup_steps(ctx, hwnd)


def popup_steps(ctx, hwnd):
    """A modal dialog owned by the target: opened, answered and closed in the background, never in front."""
    dialog = []

    def find_dialog():
        for _ in range(30):
            found = ctx.call('find_elements', window=hwnd).get('popups') or []
            if found and any('"OK"' in line for line in found[0].get('elements', [])):
                dialog[:] = [found[0]['window']]
                return
            time.sleep(.1)
        raise StepFailed('find_elements on the window did not report the dialog')

    ctx.act(hwnd, 'Open dialog', 'button', 'invoke', check=find_dialog)

    def refused():
        eid = ctx.element(hwnd, 'Submit test', 'button')
        try:
            ctx.call('element_action', element=eid, action='invoke')
        except ToolError as e:
            if 'blocked by modal popup' in str(e):
                return 'refused'
            raise
        raise StepFailed('acting on the window behind a modal dialog was not refused')
    ctx.step('act behind the modal dialog is refused', refused)
    if not dialog:
        return
    ctx.act(dialog[0], 'Dialog name', 'edit', 'set_value', 'Grace',
            check=ctx.expect_value(dialog[0], 'Dialog name', 'edit', 'Grace'))

    def closed():
        ctx.expect_text(hwnd, 'Dialog result: Grace')()
        if ctx.call('find_elements', window=hwnd).get('popups'):
            raise StepFailed('the dialog is still reported open')
    ctx.act(dialog[0], 'OK', 'button', 'invoke', check=closed)


def scenario_wpf(ctx):
    proc = popen_noactivate(['powershell', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File',
                             str(FIXTURES / 'wpf_fixture.ps1')])
    ctx.cleanups.append(proc.kill)
    hwnd = wait_window(by_title('ok-use WPF fixture'))
    assert hwnd, 'WPF fixture did not open'
    ctx.target = Target([hwnd], [proc.pid, w.window_pid(hwnd)[0]])
    ctx.sentinel.take_foreground()
    ctx.act(hwnd, 'Name', 'edit', 'set_value', 'Ada 王', allow_unsupported=True,
            check=ctx.expect_value(hwnd, 'Name', 'edit', 'Ada 王'))
    ctx.act(hwnd, 'Notes', 'edit', 'set_value', 'First line\nSecond line', allow_unsupported=True,
            check=ctx.expect_value(hwnd, 'Notes', 'edit', 'First line\nSecond line'))
    ctx.act(hwnd, 'Country', 'combobox', 'select', 'Norway', allow_unsupported=True)
    ctx.act(hwnd, 'Banana', 'listitem', 'select', allow_unsupported=True,
            check=ctx.expect_selected(hwnd, 'Banana', 'listitem'))
    ctx.act(hwnd, 'Second', 'tabitem', 'select', allow_unsupported=True)
    ctx.act(hwnd, 'Enabled', 'checkbox', 'toggle', allow_unsupported=True)
    ctx.act(hwnd, 'Submit test', 'button', 'invoke', allow_unsupported=True,
            check=ctx.expect_text(hwnd, 'Submissions: 1'))


def scenario_charmap(ctx):
    proc = popen_noactivate([r'C:\Windows\System32\charmap.exe'])
    ctx.cleanups.append(proc.kill)
    hwnd = wait_window(lambda h: w.window_pid(h)[0] == proc.pid and w.user32.IsWindowVisible(h))
    assert hwnd, 'Character Map did not open'
    ctx.target = Target([hwnd], [proc.pid])
    ctx.sentinel.take_foreground()
    edit = 'Characters to copy :'
    found = [line for line in ctx.elements(hwnd, role='edit')]
    if found and not any(edit in line for line in found):
        edit = re.search(r'"([^"]+)"', found[-1]).group(1) if '"' in found[-1] else edit
    ctx.act(hwnd, edit, 'edit', 'set_value', 'ok-use', check=ctx.expect_value(hwnd, edit, 'edit', 'ok-use'))
    ctx.act(hwnd, 'Advanced view', 'checkbox', 'toggle', allow_unsupported=True)
    ctx.act(hwnd, 'Advanced view', 'checkbox', 'toggle', allow_unsupported=True, label='toggle Advanced view back')


def scenario_notepad(ctx):
    tmp = Path(tempfile.mkdtemp(prefix='ok-use-notepad-')) / 'ok-use background test.txt'
    tmp.write_text('', encoding='utf-8')
    before = set(w.enum_windows())
    popen_noactivate(['notepad.exe', str(tmp)])
    hwnd = wait_window(lambda h: h not in before and 'ok-use background test' in w.window_text(h))
    assert hwnd, 'Notepad did not open the test file'
    ctx.target = Target([hwnd])
    ctx.sentinel.take_foreground()
    text = 'First line\nSecond line\nThird line'

    def doc():
        lines = ctx.elements(hwnd, role='document') or ctx.elements(hwnd, role='edit')
        if not lines:
            raise StepFailed('no document/edit element in Notepad')
        return lines[0].split()[0]

    def set_text():
        r = ctx.call('element_action', element=doc(), action='set_value', value=text)
        got = ctx.call('element_text', element=doc())['text'].replace('\r\n', '\n').replace('\r', '\n')
        if got.strip() != text:
            raise StepFailed(f'Notepad text is {got[:80]!r}')
        return r.get('via')

    ctx.step('set_value multi-line document', set_text, allow_unsupported=True)
    ctx.step('set_value back to empty', lambda: ctx.call('element_action', element=doc(), action='set_value',
                                                          value='').get('via'), allow_unsupported=True)
    ctx.cleanups.append(lambda: close_window(hwnd))


def scenario_calculator(ctx):
    before = set(w.enum_windows())
    subprocess.Popen(['explorer.exe', 'shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App'])
    hwnd = wait_window(lambda h: h not in before and w.window_text(h) in ('Calculator', '计算器')
                       and w.user32.IsWindowVisible(h))
    assert hwnd, 'Calculator did not open'
    ctx.target = Target([hwnd], [w.window_pid(hwnd)[0]])
    ctx.cleanups.append(lambda: close_window(hwnd))
    time.sleep(1.5)
    ctx.sentinel.take_foreground()
    ctx.step('read display', lambda: str(len(ctx.call('element_text', window=hwnd)['text'])) + ' chars')
    ctx.act(hwnd, 'Clear entry', 'button', 'invoke', allow_unsupported=True)
    for name in ('One', 'Two', 'Three'):
        ctx.act(hwnd, name, 'button', 'invoke', allow_unsupported=True)
    ctx.step('display shows 123', ctx.expect_text(hwnd, '123'))


def scenario_explorer(ctx):
    folder = Path(tempfile.mkdtemp(prefix='ok-use-explorer-'))
    for n in ('alpha.txt', 'beta.txt', 'gamma.txt'):
        (folder / n).write_text(n)
    before = set(w.enum_windows())
    subprocess.Popen(['explorer.exe', str(folder)])
    hwnd = wait_window(lambda h: h not in before and folder.name in w.window_text(h)
                       and w.class_name(h) == 'CabinetWClass')
    assert hwnd, 'Explorer did not open the test folder'
    ctx.target = Target([hwnd])  # explorer.exe also runs the taskbar: match the window, not the process
    ctx.cleanups.append(lambda: close_window(hwnd))
    time.sleep(1.5)
    ctx.sentinel.take_foreground()
    ctx.step('read file list', lambda: str(len(ctx.elements(hwnd, role='listitem'))) + ' items')
    ctx.act(hwnd, 'beta', 'listitem', 'select', allow_unsupported=True,
            check=ctx.expect_selected(hwnd, 'beta', 'listitem'))


DESKTOP = {
    'winforms': scenario_winforms,
    'wpf': scenario_wpf,
    'charmap': scenario_charmap,
    'notepad': scenario_notepad,
    'calculator': scenario_calculator,
    'explorer': scenario_explorer,
}


# -- runner -------------------------------------------------------------------------------------
def all_scenarios(args):
    scenarios = dict(DESKTOP)
    if not args.skip_web:
        import web_scenarios
        scenarios.update(web_scenarios.scenarios(args))
    if not args.skip_im:
        import im_scenarios
        scenarios.update(im_scenarios.SCENARIOS)
    return scenarios


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")  # a cp1252 console cannot print the test text
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', help='comma-separated scenario names')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--skip-web', action='store_true')
    ap.add_argument('--skip-im', action='store_true')
    ap.add_argument('--browsers', default='chrome,edge')
    ap.add_argument('--installed', action='store_true', help='test the installed ok_use package')
    ap.add_argument('--remote', action='store_true', help='go through the elevated ok-use server')
    ap.add_argument('--json', help='write results to this file')
    ap.add_argument('--sentinel', choices=('internal', 'external'), default='internal',
                    help="internal (default, strict): the stand-in user window lives in ok-use's own process, "
                         'which gives providers the most room to take the foreground; external: its own process')
    ap.add_argument('-v', '--verbose', action='store_true')
    args = ap.parse_args()
    scenarios = all_scenarios(args)
    if args.list:
        print('\n'.join(scenarios))
        return 0
    chosen = [s.strip() for s in args.only.split(',')] if args.only else list(scenarios)
    unknown = [s for s in chosen if s not in scenarios]
    if unknown:
        raise SystemExit(f'unknown scenarios: {unknown}')

    sentinel = Sentinel.create(args.sentinel == 'external')
    ok = connect(local=False if args.remote else True)
    results = {}
    with ForegroundEvents() as observer:
        for name in chosen:
            ctx = Ctx(ok, observer, sentinel, args.verbose)
            print(f'== {name}', flush=True)
            try:
                scenarios[name](ctx)
            except Exception as e:  # noqa: BLE001  (setup problems: the app is missing, a page did not load)
                ctx.steps.append(('setup', 'SKIP' if isinstance(e, Unsupported) else 'FAIL',
                                  f'{type(e).__name__}: {e}'[:240]))
                if args.verbose:
                    traceback.print_exc()
            finally:
                for cleanup in reversed(ctx.cleanups):
                    try:
                        cleanup()
                    except Exception:  # noqa: BLE001
                        pass
                ctx.pool.shutdown(wait=False)
            results[name] = ctx.steps
            for label, outcome, detail in ctx.steps:
                print(f'  {outcome:11} {label}' + (f'  -- {detail[:150]}' if outcome != 'PASS' else ''),
                      flush=True)

    print('\nSummary')
    failed = 0
    for name, steps in results.items():
        outcomes = [o for _l, o, _d in steps]
        verdict = ('FAIL' if 'FAIL' in outcomes else 'SKIP' if outcomes == ['SKIP'] else
                   'PARTIAL' if 'UNSUPPORTED' in outcomes else 'PASS')
        failed += verdict == 'FAIL'
        print(f'  {verdict:8} {name:28} ' + ' '.join(f'{o}={outcomes.count(o)}' for o in sorted(set(outcomes))))
    if args.json:
        Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
