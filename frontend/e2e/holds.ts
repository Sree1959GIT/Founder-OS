// B4-fix3 F27: the holding lines (backend: HOLD_LINES in conversation/manager.py) and the older fillers. An answer is
// a line that is none of these.
export const HOLDS =
  /^(Let me look at that|One moment|Just a (moment|second)|Bear with me|Still working on it|I'm just coming in|Let me think about that for a second)/;
export const answeredBy = (agent: string) => (l: { speaker: string; text: string }) => l.speaker === agent && !HOLDS.test(l.text);
