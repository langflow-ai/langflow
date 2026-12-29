import {
  isConsequential,
  isSecretField,
  lookAtScreen,
  press,
  resolveRef,
  typeInto,
} from "../screen-map";

const element = (id: string) => document.getElementById(id) as HTMLElement;

function show(html: string): void {
  document.body.innerHTML = html;
  let row = 0;
  for (const control of document.body.querySelectorAll<HTMLElement>("*")) {
    row += 10;
    const top = row;
    control.getBoundingClientRect = () => new DOMRect(0, top, 20, 5);
  }
  document.elementFromPoint = (_x, y) =>
    [...document.body.querySelectorAll("*")].find(
      (control) => control.getBoundingClientRect().top + 2.5 === y,
    ) ?? null;
}

const FAKE_KEY = `sk-${"a1".repeat(12)}`; // pragma: allowlist secret

describe("screen map", () => {
  it("lists controls with names and states, never its own widget", () => {
    show(`<h1>Flows</h1><button aria-expanded="true">New Flow</button>
      <input aria-label="Search" value="agents" />
      <div data-voice-control><button>Stop</button></div>`);
    const { headings, controls } = lookAtScreen();
    expect(headings).toEqual(["Flows"]);
    expect(controls).toEqual([
      'e1 button "New Flow" (expanded=true)',
      'e2 field "Search" (value "agents")',
    ]);
  });

  it("never reads a secret, in a field or in text", () => {
    show(`<input aria-label="API Key" value="hunter2" />
      <input type="password" aria-label="Login" value="hunter3" />
      <button>${FAKE_KEY}</button>`);
    const seen = JSON.stringify(lookAtScreen());
    expect(seen).not.toMatch(/hunter|a1a1/);
    expect(seen).toContain("[hidden]");
  });

  it("refuses to type into a secret field", () => {
    show('<input id="key" placeholder="Enter your token" />');
    expect(isSecretField(element("key"))).toBe(true);
  });

  it("fills a field the way a person does", () => {
    show('<input id="name" />');
    const heard = jest.fn();
    element("name").addEventListener("input", heard);
    expect(typeInto(element("name"), "Support bot")).toBe(true);
    expect((element("name") as HTMLInputElement).value).toBe("Support bot");
    expect(heard).toHaveBeenCalled();
  });

  it.each([
    ['<button id="b" data-testid="btn-delete-flow">Excluir</button>', true],
    ['<button id="b" class="bg-destructive">Weg</button>', true],
    ['<button id="b">New Flow</button>', false],
  ])("knows what needs a yes: %s", (html, expected) => {
    show(html);
    expect(isConsequential(element("b"))).toBe(expected);
  });

  it("presses, and forgets a control that left the page", () => {
    show('<button id="b">Open</button>');
    const clicked = jest.fn();
    element("b").addEventListener("click", clicked);
    lookAtScreen();
    const target = resolveRef("e1");
    press(target as Element);
    expect(clicked).toHaveBeenCalledTimes(1);
    element("b").remove();
    expect(resolveRef("e1")).toBeNull();
  });
});
