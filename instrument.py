#!/usr/bin/env python3
"""
instrument.py  —  Annotation-driven PL/SQL instrumentation generator.

Usage: python instrument.py <profile> <src_file>
       python instrument.py <profile> <src_file> --profiles <path-to-profiles.json>

Profiles are defined in profiles.json (next to this script by default).
Each profile declares how [LOG:trace] and [LOG:debug] breadcrumbs are
replaced with PL/SQL code — no code changes needed to add a new profile.

Template variables:
  {fn}      function name
  {p}       parameter name (iterated via per_param / param_format)
  {v}       variable name (iterated via per_var)
  {params}  concatenated param string (expanded via param_format)
"""
import re, sys, json
from pathlib import Path


# ── profile loading ──────────────────────────────────────────────────────────

def _default_profiles_path():
    return Path(__file__).resolve().parent / 'profiles.json'


def load_profiles(profiles_path=None):
    """Load and validate the profiles JSON file."""
    path = Path(profiles_path) if profiles_path else _default_profiles_path()
    if not path.exists():
        sys.exit(f'Profiles file not found: {path}')
    data = json.loads(path.read_text(encoding='utf-8'))
    profiles = data.get('profiles', {})
    if not profiles:
        sys.exit(f'No profiles defined in {path}')
    return profiles


# ── line helpers ─────────────────────────────────────────────────────────────

def _pad(line):
    return ' ' * (len(line) - len(line.lstrip()))

def _into_vars(line):
    """Extract variable names from an INTO clause on this line."""
    m = re.search(r'\bINTO\b\s+([\w ,]+?)(?:\s*--|$)', line, re.IGNORECASE)
    return [v.strip() for v in m.group(1).split(',')] if m else []

def _assign_var(line):
    """Extract left-hand variable from a := assignment on this line."""
    m = re.match(r'\s*(\w+)\s*:=', line)
    return m.group(1) if m else None

def _func_name(line):
    m = re.match(r'\s*FUNCTION\s+(\w+)', line, re.IGNORECASE)
    return m.group(1).lower() if m else None

def _in_params(lines, start):
    """Collect IN parameter names from the function signature at lines[start]."""
    block = ''
    for ln in lines[start:start + 15]:
        block += ln
        if re.search(r'\b(IS|AS)\b', ln, re.IGNORECASE):
            break
    return re.findall(r'(\w+)\s+IN\b', block, re.IGNORECASE)


# ── template expansion ──────────────────────────────────────────────────────

def _expand_params(template, param_format, params):
    """Expand {params} in a template using param_format for each param."""
    if '{params}' not in template:
        return template
    if not params:
        return template.replace('{params}', '')
    expanded = ''.join(param_format.replace('{p}', p) for p in params)
    return template.replace('{params}', expanded)


def _emit_entry(profile, event, pad, fn=None, params=None):
    """Expand trace_entry / trace_exit templates from the profile."""
    entries = profile.get(event, [])
    if not entries:
        return []

    out = []
    for entry in entries:
        if 'per_param' in entry:
            if params:
                for p in params:
                    line = entry['per_param'].replace('{p}', p)
                    out.append(f"{pad}{line}")
        elif 'line' in entry:
            template = entry['line']
            if fn:
                template = template.replace('{fn}', fn)
            param_format = entry.get('param_format', '')
            template = _expand_params(template, param_format, params or [])
            out.append(f"{pad}{template}")
    return out


def _emit_vars(profile, pad, vars_, fn=None):
    """Expand log_vars templates from the profile."""
    entries = profile.get('log_vars', [])
    if not entries:
        return []

    out = []
    for entry in entries:
        if 'per_var' in entry:
            for v in vars_:
                line = entry['per_var'].replace('{v}', v)
                if fn:
                    line = line.replace('{fn}', fn)
                out.append(f"{pad}{line}")
    return out


def _emit_span_decl(profile, pad):
    """Expand span_decl from the profile."""
    decl = profile.get('span_decl')
    if not decl:
        return []
    return [f"{pad}{decl}"]


# ── main processor ───────────────────────────────────────────────────────────

def instrument(src_lines, profile):
    out                = []
    current_func       = None
    func_params        = []
    trace_count        = 0
    in_decl_block      = False  # between IS and BEGIN of a function
    pending_after_semi = []     # debug lines waiting for the statement's closing ;
    last_assign_var    = None   # tracks l_x := CASE ... multi-line assignments

    for i, line in enumerate(src_lines):

        # ── track function context ───────────────────────────────────────
        fn = _func_name(line)
        if fn:
            current_func       = fn
            func_params        = _in_params(src_lines, i)
            trace_count        = 0
            in_decl_block      = False
            pending_after_semi = []
            last_assign_var    = None

        if current_func and re.match(r'\s*IS\s*$', line, re.IGNORECASE):
            in_decl_block = True

        # ── inject span declaration just before function BEGIN ────────────
        if in_decl_block and re.match(r'\s*BEGIN\b', line, re.IGNORECASE):
            in_decl_block = False
            for gen in _emit_span_decl(profile, _pad(line)):
                out.append(gen + '\n')

        # ── track last := variable (for multi-line CASE assignments) ──────
        if ':=' in line:
            v = _assign_var(line)
            if v:
                last_assign_var = v

        # ── breadcrumbs ──────────────────────────────────────────────────
        if '-- [LOG:trace]' in line:
            trace_count += 1
            out.append(line)
            if trace_count == 1:
                gen = _emit_entry(profile, 'trace_entry', _pad(line),
                                  fn=current_func, params=func_params)
            else:
                gen = _emit_entry(profile, 'trace_exit', _pad(line),
                                  fn=current_func)
            for g in gen:
                out.append(g + '\n')

        elif '-- [LOG:debug]' in line:
            out.append(line)
            vars_ = (_into_vars(line)
                     or ([_assign_var(line)] if _assign_var(line) else [])
                     or ([last_assign_var]   if last_assign_var   else []))
            gen_lines = [g + '\n' for g in _emit_vars(profile, _pad(line), vars_, fn=current_func)]
            if ';' in line:
                # single-line statement — emit immediately
                out.extend(gen_lines)
            else:
                # multi-line statement (e.g. SELECT…INTO…FROM) — defer until ;
                pending_after_semi.extend(gen_lines)

        else:
            out.append(line)

        # ── flush deferred debug lines after statement terminator ────────
        # skip lines that are pure comments — a ; inside -- text is not a terminator
        if ';' in line and not line.strip().startswith('--'):
            if pending_after_semi:
                out.extend(pending_after_semi)
                pending_after_semi.clear()
            last_assign_var = None

    return out


# ── entry point ──────────────────────────────────────────────────────────────

def main():
    # Parse args: support optional --profiles <path>
    args = [a for a in sys.argv[1:] if not a.startswith('--profiles')]
    profiles_path = None
    if '--profiles' in sys.argv:
        idx = sys.argv.index('--profiles')
        profiles_path = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else None

    if len(args) != 2:
        sys.exit(f'Usage: instrument.py <profile> <src_file> [--profiles <path>]')

    profile_name = args[0].lower()
    src_path     = Path(args[1])

    profiles = load_profiles(profiles_path)
    if profile_name not in profiles:
        available = ', '.join(sorted(profiles.keys()))
        sys.exit(f"Unknown profile '{profile_name}'. Available: {available}")

    if not src_path.exists():
        sys.exit(f'File not found: {src_path}')

    profile   = profiles[profile_name]
    src_lines = src_path.read_text(encoding='utf-8').splitlines(keepends=True)
    out_lines = instrument(src_lines, profile)

    out_dir  = src_path.parent / profile_name
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / src_path.name
    out_path.write_text(''.join(out_lines), encoding='utf-8')
    print(f'Generated: {out_path}')


if __name__ == '__main__':
    main()