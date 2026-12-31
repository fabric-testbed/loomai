/**
 * The assistant's answer as the panel shows it.
 *
 * For FABRIC queries the backend asks the model for a fixed layout
 * ("FINAL ANSWER", then "Request:" and "Result:" lines; see
 * ai-tools/shared/agents/fabric-query-reporter.md) and checks the marker
 * before it accepts the answer. The marker and the restated request are for
 * that check, not for the user, so they are removed here; the result line
 * keeps its text without the label. Only whole lines outside code blocks are
 * touched.
 */

const MARKER_RE = /^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?FINAL ANSWER(?:\*\*|__)?\s*:?\s*(?:\*\*|__)?\s*$/i;
const REQUEST_RE = /^\s{0,3}(?:\*\*|__)?Request(?:\*\*|__)?\s*:(?:\*\*|__)?\s/i;
const RESULT_RE = /^(\s{0,3})(?:\*\*|__)?Result(?:\*\*|__)?\s*:(?:\*\*|__)?\s*/i;
const INLINE_RE = /^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?FINAL ANSWER(?:\*\*|__)?\s*[:\-–—]?\s*(?:\*\*|__)?\s*(\S.*)$/i;
const INLINE_RESULT_RE = /(?:\*\*|__)?\bResult(?:\*\*|__)?\s*:(?:\*\*|__)?\s*(.*)$/i;
const FENCE_RE =/^\s{0,3}(```|~~~)/;

export function cleanAnswer(content: string): string {
  if (!content || !/FINAL ANSWER/i.test(content)) return content;
  const out: string[] = [];
  let inFence = false;
  let afterMarker = false;
  for (const line of content.split('\n')) {
    if (FENCE_RE.test(line)) {
      inFence = !inFence;
      out.push(line);
      continue;
    }
    if (!inFence && MARKER_RE.test(line)) {
      afterMarker = true;
      continue;
    }
    // Some models put it all on one line: "FINAL ANSWER Request: … Result: …".
    const inline = inFence ? null : line.match(INLINE_RE);
    if (inline) {
      const rest = inline[1];
      const result = rest.match(INLINE_RESULT_RE);
      if (result) out.push(result[1]);
      else if (!REQUEST_RE.test(rest)) out.push(rest);
      else afterMarker = true;
      continue;
    }
    if (!inFence && afterMarker) {
      if (REQUEST_RE.test(line)) continue;
      if (RESULT_RE.test(line)) {
        out.push(line.replace(RESULT_RE, '$1'));
        afterMarker = false;
        continue;
      }
      if (line.trim()) afterMarker = false;
    }
    out.push(line);
  }
  return out.join('\n').replace(/^\s*\n/, '');
}
