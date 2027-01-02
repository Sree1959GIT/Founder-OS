// B4-fix3 F27: the holding lines (backend: HOLD_LINES in conversation/manager.py) and the older fillers; B4-fix6 D1: and the longer ones (LONG_HOLDS);
// B4-fix7 D1: and the ones of a wait that goes on (STILL_HERE, STILL_PLANNING). An answer is
// a line that is none of these.
export const HOLDS =
  /^(Let me look at that|One moment|Just a (moment|second)|Bear with me|Still working on it|I'm just coming in|Let me think about that for a second|Good question(, [^.]{1,30})?\. (Let me pull|Give me a moment)|Let me look at that properly|Right(, [^.]{1,30})?\. Let me go over|I'm still with you|I'm still working out|Nearly there)/;
export const answeredBy = (agent: string) => (l: { speaker: string; text: string }) => l.speaker === agent && !HOLDS.test(l.text);
