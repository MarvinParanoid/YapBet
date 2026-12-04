import type { Schemas } from '../api/client';

/** One text box → an evidence list: a link when it starts with http(s)://, otherwise a note; empty → none. */
export function evidenceFrom(text: string): Schemas['EvidenceInput'][] {
  const t = text.trim();
  if (!t) return [];
  return /^https?:\/\/\S+$/.test(t) ? [{ kind: 'LINK', url: t }] : [{ kind: 'NOTE', text: t }];
}
