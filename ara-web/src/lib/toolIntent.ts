import type { IconName } from './icons';

export interface ToolIntent {
  icon: IconName;
  verb: string;
  target: string | null;
  label: string;
  category: 'read' | 'edit' | 'write' | 'shell' | 'search' | 'surface' | 'code' | 'other';
  isCodeMode: boolean;
}

export function truncateMiddle(text: string, max = 48): string {
  const clean = text.trim().replace(/\s+/g, ' ');
  if (clean.length <= max) return clean;
  if (clean.includes('/')) {
    const keep = max - 1;
    return `…${clean.slice(-keep)}`;
  }
  return `${clean.slice(0, max - 1)}…`;
}

function unescapePyLiteral(raw: string): string {
  return raw
    .replaceAll('\\n', '\n')
    .replaceAll('\\t', '\t')
    .replaceAll("\\'", "'")
    .replaceAll('\\"', '"')
    .replaceAll('\\\\', '\\');
}

const surfaceToolVerbs: Record<string, string> = {
  render_surface: 'Render',
  update_surface: 'Update',
  promote_surface: 'Promote',
  arrange_canvas: 'Arrange',
  remove_surface: 'Remove',
  read_canvas: 'Read',
  a2ui_create_surface: 'Render',
  a2ui_update_components: 'Update',
  a2ui_update_data_model: 'Update',
  a2ui_delete_surface: 'Remove',
};

function describeSurfaceTool(name: string, surfaceId: string | null, isCodeMode: boolean): ToolIntent | null {
  if (!Object.hasOwn(surfaceToolVerbs, name)) return null;
  const verb = surfaceToolVerbs[name];
  const target = surfaceId ? truncateMiddle(surfaceId, 44) : null;
  const fallback = name.endsWith('_canvas') ? 'Canvas' : 'surface';
  return { icon: 'layout-dashboard', verb, target, label: verb + ' ' + (target ?? fallback), category: 'surface', isCodeMode };
}

/**
 * Conservatively scan simple top-level Code Mode Python calls (`await read_file(...)`,
 * `edit_file(...)`, `write_file(...)`, `shell(...)`, `a2ui_create_surface(...)`) while
 * skipping comments and string bodies. Falls back to `null` for control flow or
 * dynamic expressions so we never fabricate intent.
 */
function inspectRunCodeLiteral(code: string): ToolIntent | null {
  const trimmed = code.trim();
  if (!trimmed) return null;

  // Strip full-line comments and blank lines; reject control-flow constructs.
  const logicalLines: string[] = [];
  let inTriple: string | null = null;
  for (const rawLine of trimmed.split('\n')) {
    const line = rawLine.trim();
    if (inTriple) {
      if (line.includes(inTriple)) inTriple = null;
      continue;
    }
    if (!line || line.startsWith('#')) continue;
    if (/^(if|for|while|def|class|try|with|async\s+def)\b/.test(line)) {
      return null;
    }
    const tripleStart = line.match(/(?:[rRbBuUfF]{0,2})('''|""")/);
    if (tripleStart) {
      const delim = tripleStart[1];
      const firstIdx = line.indexOf(delim);
      const secondIdx = line.indexOf(delim, firstIdx + 3);
      if (secondIdx === -1) inTriple = delim;
    }
    logicalLines.push(line);
  }

  // Only summarize when the script is a single concise top-level tool call.
  const callRegex =
    /(?:^|(?:[a-zA-Z_]\w*\s*=\s*))(?:await\s+)?(read_file|edit_file|write_file|shell|grep|list_files|file_info|a2ui_create_surface|a2ui_update_components|a2ui_update_data_model|a2ui_delete_surface|render_surface|update_surface|promote_surface|arrange_canvas|remove_surface|read_canvas)\s*\(([\s\S]*)\)\s*$/;
  const singleLineMatch = trimmed.match(callRegex);
  if (!singleLineMatch || logicalLines.length > 3) {
    // Allow multiline triple-quoted string inside a single shell/edit/write call
    if (!singleLineMatch) return null;
  }

  const fnName = singleLineMatch[1];
  const argsSlice = singleLineMatch[2];

  const extractStringArg = (kwNames: string[]): string | null => {
    for (const kw of kwNames) {
      const kwTriple = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?('''|""")([\\s\\S]*?)\\1`),
      );
      if (kwTriple) return kwTriple[2];
      const kwDouble = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?"((?:\\\\.|[^"\\\\])*)"`),
      );
      if (kwDouble) return unescapePyLiteral(kwDouble[1]);
      const kwSingle = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?'((?:\\\\.|[^'\\\\])*)'`),
      );
      if (kwSingle) return unescapePyLiteral(kwSingle[1]);
    }
    const posTriple = argsSlice.match(/^\s*[rRbBuU]?('''|""")([\s\S]*?)\1/);
    if (posTriple) return posTriple[2];
    const posDouble = argsSlice.match(/^\s*[rRbBuU]?"((?:\\.|[^"\\])*)"/);
    if (posDouble) return unescapePyLiteral(posDouble[1]);
    const posSingle = argsSlice.match(/^\s*[rRbBuU]?'((?:\\.|[^'\\])*)'/);
    if (posSingle) return unescapePyLiteral(posSingle[1]);
    return null;
  };

  if (fnName === 'read_file' || fnName === 'file_info') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-text',
      verb: 'Read',
      target,
      label: target ? `Read ${target}` : 'Read file',
      category: 'read',
      isCodeMode: true,
    };
  }

  if (fnName === 'edit_file') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Edit',
      target,
      label: target ? `Edit ${target}` : 'Edit file',
      category: 'edit',
      isCodeMode: true,
    };
  }

  if (fnName === 'write_file') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Write',
      target,
      label: target ? `Write ${target}` : 'Write file',
      category: 'write',
      isCodeMode: true,
    };
  }

  if (fnName === 'shell') {
    const cmd = extractStringArg(['command', 'cmd']);
    const firstLine = cmd ? cmd.trim().split('\n', 1)[0] : null;
    const target = firstLine ? truncateMiddle(firstLine, 54) : null;
    return {
      icon: 'terminal',
      verb: 'Run',
      target,
      label: target ? `$ ${target}` : 'Run shell command',
      category: 'shell',
      isCodeMode: true,
    };
  }

  if (fnName === 'grep' || fnName === 'list_files') {
    const q = extractStringArg(['pattern', 'query', 'path']);
    const target = q ? truncateMiddle(q, 48) : null;
    return {
      icon: 'folder-search',
      verb: fnName === 'grep' ? 'Search' : 'List',
      target,
      label: target ? `${fnName === 'grep' ? 'Search' : 'List'} ${target}` : fnName,
      category: 'search',
      isCodeMode: true,
    };
  }

  return describeSurfaceTool(fnName, extractStringArg(['surface_id']), true);
}

export function describeToolIntent(name: string, argsRaw: string): ToolIntent {
  let parsed: Record<string, unknown> | null = null;
  if (argsRaw.trim()) {
    try {
      const obj = JSON.parse(argsRaw);
      if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
        parsed = obj as Record<string, unknown>;
      }
    } catch {
      // partial JSON while streaming
    }
  }

  if (name === 'run_code') {
    const code = typeof parsed?.code === 'string' ? parsed.code : null;
    if (code) {
      const literal = inspectRunCodeLiteral(code);
      if (literal) return literal;
    }
    return {
      icon: 'terminal',
      verb: 'Run Python',
      target: null,
      label: 'Run Python',
      category: 'code',
      isCodeMode: true,
    };
  }

  const pickStr = (keys: string[]): string | null => {
    if (!parsed) return null;
    for (const k of keys) {
      const v = parsed[k];
      if (typeof v === 'string' && v.trim()) return v.trim();
    }
    return null;
  };

  if (name === 'read_file' || name === 'file_info') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-text',
      verb: 'Read',
      target,
      label: target ? `Read ${target}` : 'Read file',
      category: 'read',
      isCodeMode: false,
    };
  }

  if (name === 'edit_file') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Edit',
      target,
      label: target ? `Edit ${target}` : 'Edit file',
      category: 'edit',
      isCodeMode: false,
    };
  }

  if (name === 'write_file') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Write',
      target,
      label: target ? `Write ${target}` : 'Write file',
      category: 'write',
      isCodeMode: false,
    };
  }

  if (name === 'shell') {
    const cmd = pickStr(['command', 'cmd']);
    const first = cmd ? cmd.split('\n', 1)[0] : null;
    const target = first ? truncateMiddle(first, 54) : null;
    return {
      icon: 'terminal',
      verb: 'Run',
      target,
      label: target ? `$ ${target}` : 'Run shell',
      category: 'shell',
      isCodeMode: false,
    };
  }

  if (name === 'grep' || name === 'list_files' || name === 'glob') {
    const q = pickStr(['pattern', 'query', 'path']);
    const target = q ? truncateMiddle(q, 48) : null;
    return {
      icon: 'folder-search',
      verb: name === 'grep' ? 'Search' : 'List',
      target,
      label: target ? `${name === 'grep' ? 'Search' : 'List'} ${target}` : name,
      category: 'search',
      isCodeMode: false,
    };
  }

  if (name === 'browser_cdp' || name.includes('web') || name.includes('fetch')) {
    const u = pickStr(['url', 'query', 'action']);
    const target = u ? truncateMiddle(u, 48) : null;
    return {
      icon: 'globe',
      verb: name,
      target,
      label: target ? `${name} · ${target}` : name,
      category: 'other',
      isCodeMode: false,
    };
  }

  const surfaceTool = describeSurfaceTool(name, pickStr(['surface_id']), false);
  if (surfaceTool) return surfaceTool;

  const fallback = pickStr(['path', 'file_path', 'command', 'pattern', 'query', 'url']);
  const target = fallback ? truncateMiddle(fallback, 48) : null;
  return {
    icon: 'wrench',
    verb: name,
    target,
    label: target ? `${name} · ${target}` : name,
    category: 'other',
    isCodeMode: false,
  };
}
