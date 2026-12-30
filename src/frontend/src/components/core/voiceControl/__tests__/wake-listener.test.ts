import { WakeListener } from "../wake-listener";
import { afterWakePhrase } from "../wake-phrase";

type Fake = {
  lang: string;
  start: jest.Mock;
  abort: jest.Mock;
  onresult: (event: unknown) => void;
  onerror: (event: unknown) => void;
  onend: () => void;
};

describe("afterWakePhrase", () => {
  it.each([
    ["Hey assistant", ""],
    ["hey, Assistant. Open the settings", "Open the settings"],
    ["ei assistente, abre as configurações", "abre as configurações"],
    ["e aí assistente roda o fluxo", "roda o fluxo"],
    ["hola asistente crea un flujo", "crea un flujo"],
    ["hé assistant ouvre les paramètres", "ouvre les paramètres"],
    ["ヘイ、アシスタント、設定を開いて", "設定を開いて"],
    ["헤이 어시스턴트 설정 열어", "설정 열어"],
    ["嘿助手，打开设置", "打开设置"],
    ["Rei assistant abre as configurações", "abre as configurações"],
    ["Ei assiste", ""],
    ["Selam asistan ayarları aç", "ayarları aç"],
    ["Hallo Assistentin öffne die Einstellungen", "öffne die Einstellungen"],
    ["Ehi Assistant Apri le impostazioni", "Apri le impostazioni"],
  ])("hears the phrase in %s", (said, command) => {
    expect(afterWakePhrase(said)).toBe(command);
  });

  it.each([
    "",
    "the assistant is nice",
    "hey, can you assist me",
    "they assistants",
    "abre o assistente",
    "hey Assisi",
    "yesterday he assisted, delete the old flow",
    "he assists the team",
    "is he assisting you",
    "hi, assistance is on the way",
  ])("ignores %s", (said) => {
    expect(afterWakePhrase(said)).toBeNull();
  });
});

describe("WakeListener", () => {
  const heard: Fake[] = [];
  const say = (transcript: string) =>
    heard.at(-1)?.onresult({ results: [[{ transcript }]] });

  beforeEach(() => {
    jest.useFakeTimers();
    heard.length = 0;
    (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition =
      class {
        start = jest.fn();
        abort = jest.fn();
        constructor() {
          heard.push(this as unknown as Fake);
        }
      };
  });

  afterEach(() => jest.useRealTimers());

  it("wakes once and hands over the command after a pause", async () => {
    const onWake = jest.fn();
    const listener = new WakeListener(onWake);
    await listener.start();
    say("we were talking");
    expect(onWake).not.toHaveBeenCalled();

    say("hey assistant");
    const command = listener.handOver();
    await jest.advanceTimersByTimeAsync(400);
    say("hey assistant open");
    await jest.advanceTimersByTimeAsync(400);
    say("hey assistant open the settings");
    await jest.advanceTimersByTimeAsync(1000);

    await expect(command).resolves.toBe("open the settings");
    expect(onWake).toHaveBeenCalledTimes(1);
    expect(heard[0].abort).toHaveBeenCalled();
  });

  it("listens again when the browser ends recognition", async () => {
    await new WakeListener(jest.fn()).start();
    heard[0].onend();
    await jest.advanceTimersByTimeAsync(400);
    expect(heard).toHaveLength(2);
  });

  it("gives up when the browser refuses", async () => {
    await new WakeListener(jest.fn()).start();
    heard[0].onerror({ error: "not-allowed" });
    heard[0].onend();
    await jest.advanceTimersByTimeAsync(60_000);
    expect(heard).toHaveLength(1);
  });

  it("backs off while the speech service fails and works again after", async () => {
    await new WakeListener(jest.fn()).start();
    for (let tries = 0; tries < 10; tries += 1) {
      heard.at(-1)?.onerror({ error: "network" });
      heard.at(-1)?.onend();
      await jest.advanceTimersByTimeAsync(30_000);
    }
    const tries = heard.length;
    expect(tries).toBeLessThan(11);
    await jest.advanceTimersByTimeAsync(40_000);
    expect(heard.length).toBeGreaterThan(tries);
  });

  describe("in a browser that is not in English", () => {
    const track = { stop: jest.fn() };
    const getUserMedia = jest.fn();
    const hears = (lang: string, transcript: string) =>
      heard
        .find((ear) => ear.lang === lang)
        ?.onresult({ results: [[{ transcript }]] });
    const shareMicrophone = () =>
      Object.assign(
        (window as unknown as { SpeechRecognition: object }).SpeechRecognition,
        { available: jest.fn() },
      );

    beforeEach(() => {
      jest.clearAllMocks();
      jest.spyOn(navigator, "language", "get").mockReturnValue("it-IT");
      getUserMedia.mockResolvedValue({
        getTracks: () => [track],
        getAudioTracks: () => [track],
      });
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia },
      });
    });

    afterEach(() => {
      jest.restoreAllMocks();
      Reflect.deleteProperty(navigator, "mediaDevices");
    });

    it("hears the English phrase and takes the request in the person's language", async () => {
      shareMicrophone();
      const onWake = jest.fn();
      const listener = new WakeListener(onWake);
      await listener.start();
      expect(heard.map((ear) => ear.lang)).toEqual(["en-US", "it-IT"]);
      expect(heard[1].start).toHaveBeenCalledWith(track);

      hears("en-US", "hey assistant");
      hears("en-US", "hey assistant I really important");
      hears("it-IT", "Ehi Assistant Apri le impostazioni");
      const command = listener.handOver();
      await jest.advanceTimersByTimeAsync(1000);

      await expect(command).resolves.toBe("Apri le impostazioni");
      expect(onWake).toHaveBeenCalledTimes(1);
      expect(track.stop).toHaveBeenCalled();
    });

    it("sends no request when only the English recognizer understood", async () => {
      shareMicrophone();
      const listener = new WakeListener(jest.fn());
      await listener.start();
      hears("it-IT", "Jay Assistant adrians Configura");
      expect(listener.woke).toBe(false);
      hears("en-US", "hey assistant Andreas configur");
      expect(listener.woke).toBe(true);
      const command = listener.handOver();
      await jest.advanceTimersByTimeAsync(1000);
      await expect(command).resolves.toBe("");
    });

    it("listens only for the phrase where recognizers cannot share a microphone", async () => {
      await new WakeListener(jest.fn()).start();
      expect(heard.map((ear) => ear.lang)).toEqual(["en-US"]);
      expect(getUserMedia).not.toHaveBeenCalled();
    });

    it("closes the microphone when it was stopped while the browser opened it", async () => {
      shareMicrophone();
      const listener = new WakeListener(jest.fn());
      const starting = listener.start();
      listener.stop();
      await starting;
      expect(track.stop).toHaveBeenCalled();
      expect(heard).toHaveLength(0);
    });
  });
});
