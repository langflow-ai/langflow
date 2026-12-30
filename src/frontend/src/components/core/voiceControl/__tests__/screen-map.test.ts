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
    const box = new DOMRect(0, top, 20, 5);
    control.getBoundingClientRect = () => box;
    control.getClientRects = () => [box] as unknown as DOMRectList;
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

  it("knows a revealed secret by its label alone", () => {
    show(`<span id="title">API Key</span>
      <input id="f1" aria-labelledby="title" value="hunter2" />
      <label for="f2">Client secret</label><input id="f2" value="hunter3" />`);
    expect(JSON.stringify(lookAtScreen())).not.toContain("hunter");
    expect(isSecretField(element("f1"))).toBe(true);
    expect(isSecretField(element("f2"))).toBe(true);
  });

  it("leaves out what a person cannot press, but tells what is disabled", () => {
    show(`<div id="box"><button style="visibility:hidden">Ghost</button>
      <button id="through">Through</button>
      <button disabled id="off">Save</button></div>`);
    const at = document.elementFromPoint;
    // The pointer goes through both buttons and lands on their container.
    document.elementFromPoint = (x, y) => {
      const hit = at.call(document, x, y);
      return hit?.closest("button") ? element("box") : hit;
    };
    expect(lookAtScreen().controls).toEqual(['e1 button "Save" (disabled)']);
  });

  it("reads a title that lets clicks through, as on a canvas note", () => {
    show('<div id="note"><h2>Quick start</h2></div>');
    document.elementFromPoint = () => element("note");
    expect(lookAtScreen().headings).toEqual(["Quick start"]);
  });

  it("finds a link that wraps over two lines", () => {
    show('<p id="text"><a id="link" href="/docs">Read the docs</a></p>');
    const lines = [new DOMRect(50, 200, 20, 10), new DOMRect(0, 210, 20, 10)];
    element("link").getClientRects = () => lines as unknown as DOMRectList;
    document.elementFromPoint = (_x, y) => element(y < 212 ? "link" : "text");
    expect(lookAtScreen().controls).toEqual(['e1 a "Read the docs"']);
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
    ['<button id="b" data-testid="deploy-btn-flow">Implantar</button>', true],
    ['<button id="b" data-consequential="true">Atualizar</button>', true],
    ['<button id="b" data-consequential="false">Next</button>', false],
    [
      '<button id="b" data-testid="deployments-btn">Deployments</button>',
      false,
    ],
    ['<button id="b" data-testid="deployment-details-close">X</button>', false],
    ['<button id="b" data-testid="delete-deployment-1">X</button>', true],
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
