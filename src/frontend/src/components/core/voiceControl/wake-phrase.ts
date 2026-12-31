/**
 * "Hey assistant", as recognizers write it in the languages Langflow ships:
 * "ei assistente", "hé assistant", "アシスタント", "嘿助手" and so on.
 */
const GREETING =
  "hey|ehi|hei|hi|hay|he|eh|ey|ay|ei|é|e aí|oi|ok|okay|olá|hola|oye|hé|salut|hallo|merhaba|selam|rei";
/** Not "assisted", "assisting" or "assistance". "Assiste" is how recognizers cut "assistente" short. */
const NAME = "ass?ist(?:[ae]nt\\p{L}*|[ae]n|e)(?!\\p{L})";
const WAKE = new RegExp(
  `(?<!\\p{L})(?:${GREETING})(?!\\p{L})[\\s,.!]*(?:${NAME})` +
    "|(?:hey|ヘイ|ねえ|헤이|嘿|嗨)[\\s,、，]*(?:アシスタント|어시스턴트|助手|助理)",
  "iu",
);

/** What was said after the wake phrase, or null when the phrase was not said. */
export function afterWakePhrase(transcript: string): string | null {
  const match = WAKE.exec(transcript);
  if (!match) return null;
  return transcript
    .slice(match.index + match[0].length)
    .replace(/^[\s,.!?:;、，。]+/, "")
    .trim();
}
