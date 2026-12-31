/** Reads and drives the visible controls, by short refs instead of screen coordinates. */

const CONTROLS =
  'a[href],button,input,textarea,select,summary,[contenteditable="true"],' +
  '[role="button"],[role="tab"],[role="switch"],[role="checkbox"],[role="radio"],' +
  '[role="option"],[role="menuitem"],[role="combobox"],[role="link"]';
const MAX_CONTROLS = 120;
const MAX_NAME = 90;
export const WIDGET_ATTRIBUTE = "data-voice-control";

const SECRET_FIELD =
  /pass(word|wd)|secret|token|api[-_ ]?key|credential|private[-_ ]?key/i;
// A key shown as text: a known prefix, or a long run that mixes letters and digits.
const SECRET_TEXT =
  /\b(?:sk|pk|ghp|gho|xox[abp]|AKIA)[-_A-Za-z0-9]{8,}|\b(?=[-_A-Za-z0-9]*[0-9])(?=[-_A-Za-z0-9]*[A-Za-z])(?![0-9a-f]{8}-)[-_A-Za-z0-9]{32,}/g;

/** Test ids stay in English whatever language the page shows; the button style covers the rest. */
const CONSEQUENTIAL =
  /delete|remove|trash|destroy|revoke|logout|log-out|sign-?out|regenerate|publish|deploy(?![a-z])|overwrite|clear-chat/i;
const DESTRUCTIVE_STYLE = /(^|\s)(bg|text)-(destructive|status-red)\b/;

let refs = new Map<string, WeakRef<Element>>();

export const redact = (text: string) => text.replace(SECRET_TEXT, "[hidden]");

const clean = (text: string | null | undefined) =>
  redact((text ?? "").replace(/\s+/g, " ").trim()).slice(0, MAX_NAME);

/** What the page calls this control, apart from its own content. */
function labelsOf(element: Element): (string | null | undefined)[] {
  const labelledBy = element
    .getAttribute("aria-labelledby")
    ?.split(/\s+/)
    .map((id) => document.getElementById(id)?.textContent ?? "")
    .join(" ");
  const label =
    "labels" in element
      ? (element as HTMLInputElement).labels?.[0]?.textContent
      : null;
  return [element.getAttribute("aria-label"), labelledBy, label];
}

function labelOf(element: Element): string {
  return clean(
    labelsOf(element).find(Boolean) ||
      element.textContent ||
      element.getAttribute("placeholder") ||
      element.getAttribute("title") ||
      element.getAttribute("data-testid"),
  );
}

export function isSecretField(element: Element): boolean {
  if (element instanceof HTMLInputElement && element.type === "password") {
    return true;
  }
  const names = ["name", "id", "autocomplete", "data-testid", "placeholder"];
  return [
    ...names.map((name) => element.getAttribute(name)),
    ...labelsOf(element),
  ].some((text) => SECRET_FIELD.test(text ?? ""));
}

const isField = (
  element: Element,
): element is HTMLInputElement | HTMLTextAreaElement =>
  element instanceof HTMLTextAreaElement ||
  (element instanceof HTMLInputElement &&
    !["checkbox", "radio", "button", "submit", "file", "range"].includes(
      element.type,
    ));

const isEditable = (element: Element): element is HTMLElement =>
  element instanceof HTMLElement &&
  element.getAttribute("contenteditable") === "true";

const isDisabled = (element: Element) =>
  element.matches(":disabled") ||
  element.getAttribute("aria-disabled") === "true";

/**
 * In view and not covered, so a control behind a dialog is never listed or clicked.
 * `clickThrough`: the pointer may land on the container, as it does for text and disabled buttons.
 */
function isReachable(
  element: Element,
  clickThrough = isDisabled(element),
): boolean {
  if (element.closest(`[${WIDGET_ATTRIBUTE}],[aria-hidden="true"],[inert]`)) {
    return false;
  }
  if (getComputedStyle(element).visibility === "hidden") return false;
  // A link that wraps has one box per line, and the middle of them all can miss it.
  return [...element.getClientRects()].some(({ left, top, width, height }) => {
    if (width < 2 || height < 2) return false;
    const x = left + width / 2;
    const y = top + height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return false;
    const hit = document.elementFromPoint(x, y);
    return (
      !!hit &&
      (element.contains(hit) ||
        (clickThrough && hit.contains(element)) ||
        !!hit.closest(`[${WIDGET_ATTRIBUTE}]`))
    );
  });
}

function describe(element: Element, ref: string): string {
  const role =
    element.getAttribute("role") ??
    (isField(element) ? "field" : element.tagName.toLowerCase());
  const states: string[] = [];
  if (isSecretField(element)) states.push("secret, only the person may fill");
  else if (isField(element) && element.value) {
    states.push(`value "${clean(element.value)}"`);
  }
  for (const name of ["checked", "selected", "expanded"]) {
    const value = element.getAttribute(`aria-${name}`);
    if (value) states.push(`${name}=${value}`);
  }
  if (isDisabled(element)) states.push("disabled");
  const details = states.length > 0 ? ` (${states.join(", ")})` : "";
  return `${ref} ${role} "${labelOf(element)}"${details}`;
}

export function lookAtScreen(): {
  headings: string[];
  controls: string[];
  more?: number;
} {
  refs = new Map();
  const reachable = [...document.querySelectorAll(CONTROLS)].filter((control) =>
    isReachable(control),
  );
  const controls = reachable.slice(0, MAX_CONTROLS).map((element, index) => {
    const ref = `e${index + 1}`;
    refs.set(ref, new WeakRef(element));
    return describe(element, ref);
  });
  const headings = [
    ...document.querySelectorAll('h1,h2,h3,[role="heading"],[role="alert"]'),
  ]
    .filter((heading) => isReachable(heading, true))
    .slice(0, 20)
    .map((heading) => clean(heading.textContent))
    .filter(Boolean);
  const more = reachable.length - controls.length;
  return { headings, controls, ...(more > 0 && { more }) };
}

/** The control behind a ref, or null once it left the screen. */
export function resolveRef(ref: string): Element | null {
  const element = refs.get(ref)?.deref();
  return element?.isConnected && isReachable(element) ? element : null;
}

export const nameOf = labelOf;

/** Whether pressing this control does something the person may not be able to take back. */
export function isConsequential(element: Element): boolean {
  const control = element.closest(CONTROLS) ?? element;
  // A menu button only shows its items, and each item is judged when it is pressed.
  if (control.getAttribute("aria-haspopup")) return false;
  if (control.getAttribute("data-consequential") === "true") return true;
  if (DESTRUCTIVE_STYLE.test(control.getAttribute("class") ?? "")) return true;
  const own = [
    control.getAttribute("data-testid"),
    control.getAttribute("aria-label"),
    control.textContent,
  ];
  const icons = [...control.querySelectorAll("[data-testid]")].map((icon) =>
    icon.getAttribute("data-testid"),
  );
  return [...own, ...icons].some(
    (text) => typeof text === "string" && CONSEQUENTIAL.test(text),
  );
}

/** The button that Enter would press in this field's form. */
export const submitButtonOf = (element: Element): Element | null =>
  element
    .closest("form")
    ?.querySelector('button[type="submit"],button:not([type])') ?? null;

/** Radix opens menus on pointer down, so a bare `click()` is not enough. */
export function press(element: Element): void {
  const { left, top, width, height } = element.getBoundingClientRect();
  const init = {
    bubbles: true,
    cancelable: true,
    composed: true,
    button: 0,
    clientX: left + width / 2,
    clientY: top + height / 2,
  };
  const pointer = {
    ...init,
    pointerId: 1,
    pointerType: "mouse",
    isPrimary: true,
  };
  element.dispatchEvent(new PointerEvent("pointerdown", pointer));
  element.dispatchEvent(new MouseEvent("mousedown", init));
  if (element instanceof HTMLElement) element.focus({ preventScroll: true });
  element.dispatchEvent(new PointerEvent("pointerup", pointer));
  element.dispatchEvent(new MouseEvent("mouseup", init));
  if (element instanceof HTMLElement) element.click();
  else element.dispatchEvent(new MouseEvent("click", init));
}

/** Types as React expects: through the native setter, then an input event. */
export function typeInto(element: Element, text: string): boolean {
  if (isField(element)) {
    if (element.disabled || element.readOnly) return false;
    element.focus({ preventScroll: true });
    const prototype =
      element instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(
      element,
      text,
    );
    element.dispatchEvent(new Event("input", { bubbles: true }));
    element.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }
  if (isEditable(element)) {
    element.focus({ preventScroll: true });
    element.textContent = text;
    element.dispatchEvent(new InputEvent("input", { bubbles: true }));
    return true;
  }
  return false;
}

export function submitField(element: Element): void {
  const key = { key: "Enter", code: "Enter", bubbles: true, cancelable: true };
  const handled = !element.dispatchEvent(new KeyboardEvent("keydown", key));
  element.dispatchEvent(new KeyboardEvent("keyup", key));
  if (!handled) element.closest("form")?.requestSubmit();
}

function scrollableParent(start: Element | null): Element | null {
  for (let node = start; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node);
    if (
      node.scrollHeight > node.clientHeight + 4 &&
      /auto|scroll/.test(overflowY)
    ) {
      return node;
    }
  }
  return null;
}

export function scrollScreen(
  direction: "up" | "down" | "top" | "bottom",
  from: Element | null,
): boolean {
  const target =
    scrollableParent(
      from ?? document.elementFromPoint(innerWidth / 2, innerHeight / 2),
    ) ?? document.scrollingElement;
  if (!target) return false;
  const page = target.clientHeight * 0.8;
  const before = target.scrollTop;
  const top = {
    up: before - page,
    down: before + page,
    top: 0,
    bottom: target.scrollHeight,
  }[direction];
  target.scrollTo({ top, behavior: "instant" });
  return target.scrollTop !== before;
}
