import type { PlaygroundArtifactKind } from "@/types/chat";
import {
  extractArtifactLibTokens,
  replaceArtifactLibTokens,
} from "./artifact-lib-tokens";
import {
  PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX,
  PLAYGROUND_ARTIFACT_LIBS,
  playgroundArtifactCsp,
} from "./playground-artifact.constants";

export interface BuildArtifactSrcdocOptions {
  content: string;
  kind: PlaygroundArtifactKind;
  /** Page origin the libraries are served from, e.g. `window.location.origin`. */
  origin: string;
  /** Translated message shown inside the frame when a library never loaded. */
  libraryErrorMessage: string;
  /** Translated message shown inside the frame when the CSP blocked a remote
   * image, font, stylesheet or script the artifact asked for. */
  resourceBlockedMessage: string;
}

/** Any `<meta http-equiv="content-security-policy">` the artifact ships with.
 * The first policy in a document wins for anything it forbids, but a second
 * one can only narrow, never widen — so the artifact's own meta cannot loosen
 * ours. We still drop it: an artifact that forbids its own bundled library
 * would otherwise render blank with no explanation. */
const ARTIFACT_CSP_META_RE =
  /<meta\b[^>]*http-equiv\s*=\s*["']?content-security-policy["']?[^>]*>/gi;

const HEAD_OPEN_RE = /<head\b[^>]*>/i;
const HTML_OPEN_RE = /<html\b[^>]*>/i;

/** Embeds a value as a JavaScript string literal that cannot end the enclosing
 * `<script>` element. */
const jsLiteral = (value: string): string =>
  JSON.stringify(value).replace(/</g, "\\u003c");

const IN_FRAME_ALERT_STYLE =
  "margin:0;padding:12px 16px;font:13px/1.5 ui-sans-serif,system-ui,sans-serif;" +
  "color:#7f1d1d;background:#fef2f2;border-bottom:1px solid #fecaca;" +
  "white-space:pre-wrap;overflow-wrap:anywhere";

interface GuardScriptOptions {
  expectedGlobals: string[];
  hasUnknownLib: boolean;
  libraryErrorMessage: string;
  resourceBlockedMessage: string;
}

/**
 * Explains, in the frame, the two failures the user would otherwise read as a
 * broken feature.
 *
 * A library that did not come up: a missing file is served as the app's
 * `index.html` with status 200, so it reaches the frame as broken JavaScript
 * rather than as a load error, and checking the global the UMD build defines
 * is the only reliable signal. The capture-phase `error` listener additionally
 * catches a genuine load failure.
 *
 * A resource the CSP blocked: the frame runs in an opaque origin, so its CSP
 * violations never reach DevTools or the host page — `securitypolicyviolation`
 * inside the frame is the only signal, and without it a blocked remote image
 * is just a broken-image glyph.
 *
 * One notice element, and the two messages give opposite advice: the library
 * one says run the flow again, the blocked one says this will never work. A
 * violation fires during parse and the library check runs on `load`, so when
 * both happen the blocked message wins and the library failure is never named.
 * That is the better default, not a wash: a blocked resource is the artifact's
 * own doing and the user can act on it, while a failed bundled library means
 * this deployment is not serving its own files — rare, and a retry would not
 * be the user's job to discover. Flip the order only with evidence that
 * artifacts routinely hit both at once.
 */
const guardScript = ({
  expectedGlobals,
  hasUnknownLib,
  libraryErrorMessage,
  resourceBlockedMessage,
}: GuardScriptOptions): string => `<script>(function(){
var shown=false;
function show(attribute,text){
  if(shown)return;shown=true;
  var box=document.createElement("div");
  box.setAttribute("role","alert");
  box.setAttribute(attribute,"true");
  box.setAttribute("style",${jsLiteral(IN_FRAME_ALERT_STYLE)});
  box.textContent=text;
  function insert(){
    var root=document.body||document.documentElement;
    root.insertBefore(box,root.firstChild);
  }
  if(document.body)insert();
  else document.addEventListener("DOMContentLoaded",insert);
}
document.addEventListener("securitypolicyviolation",function(){
  show("data-artifact-blocked-resource",${jsLiteral(resourceBlockedMessage)});
});
window.addEventListener("error",function(event){
  var target=event.target;
  if(target&&target!==window&&target.tagName==="SCRIPT")show("data-artifact-library-error",${jsLiteral(libraryErrorMessage)});
},true);
function check(){
  var missing=${JSON.stringify(expectedGlobals)}.filter(function(name){return typeof window[name]==="undefined";});
  if(missing.length||${hasUnknownLib ? "true" : "false"})show("data-artifact-library-error",${jsLiteral(libraryErrorMessage)});
}
if(document.readyState==="complete")check();
else window.addEventListener("load",check);
})();</script>`;

/** A `flowchart`/`graph` with no direction, or a top-down one. Mermaid lays
 * these out downward and centres the root over the widest row, which is the
 * only layout whose starting point can land outside a frame scrolled to its
 * origin. Every other Mermaid diagram — `LR`/`RL` flowcharts, sequence, gantt,
 * class, ER, timeline, gitGraph — starts at the left, where the frame already
 * opens. Measured, not assumed: a staggered `LR` flowchart puts a branch
 * target above its own start node, so a purely geometric "bring the topmost
 * row into view" rule scrolls past the start of exactly the diagram the
 * reader needs. */
const TOP_DOWN_MERMAID_RE =
  /^\s*(?:flowchart|graph)(?:\s+(?:TB|TD))?\s*(?:;|\r?\n|$)/i;

/** Brings a top-down diagram's first row of labels into view once, and only
 * when none of that row is on screen. A row rather than the single topmost
 * label, because labels in one row can differ by a sub-pixel and the wrong one
 * would aim the scroll at the wrong place. */
const FIRST_VIEW_SCROLL = `  (function(){
    var page=document.scrollingElement||document.documentElement;
    var overflow=page.scrollWidth-page.clientWidth;
    if(overflow<=0||!svg)return;
    var boxes=[],labels=svg.querySelectorAll("text,foreignObject"),i,box;
    for(i=0;i<labels.length;i++){
      box=labels[i].getBoundingClientRect();
      if(box.width>0&&box.height>0)boxes.push(box);
    }
    if(!boxes.length)return;
    var first=boxes[0];
    for(i=1;i<boxes.length;i++)if(boxes[i].top<first.top)first=boxes[i];
    var view=page.scrollLeft,left=first.left,right=first.right;
    for(i=0;i<boxes.length;i++){
      if(boxes[i].top>=first.top+first.height)continue;
      left=Math.min(left,boxes[i].left);
      right=Math.max(right,boxes[i].right);
    }
    left+=view;right+=view;
    if(right<view||left>view+page.clientWidth){
      page.scrollLeft=Math.max(0,Math.min(overflow,(left+right-page.clientWidth)/2));
    }
  })();`;

/** Wraps a Mermaid source string in a document that renders it with the
 * bundled Mermaid build and surfaces Mermaid's own parse error in-frame.
 *
 * Mermaid sizes its SVG to the frame (`width="100%"` plus an inline
 * `max-width`), which in a ~265px panel shrinks a 17-node diagram to a third
 * of its size: the labels render at about 5px and nothing scrolls, because
 * there is no overflow to scroll. Restoring the viewBox width as the SVG's own
 * width keeps the text at its authored size and lets the frame scroll in both
 * axes instead. A diagram narrower than the frame keeps its size too, so small
 * diagrams gain no scrollbars.
 *
 * A top-down flowchart centres its root over the widest row, so at natural
 * width the top of the diagram can sit past the right edge and the panel opens
 * on empty canvas. Those documents — and only those — bring the diagram's
 * first row of labels into view, and only when none of it is on screen
 * already. The vertical scroll always stays at the top, because a diagram is
 * read downward from there. */
const mermaidDocument = (source: string): string => `<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{margin:0}
body{padding:16px;background:#fff;overflow:auto}
#artifact-mermaid{display:inline-block}
#artifact-mermaid svg{height:auto}
#artifact-mermaid pre{margin:0;font:13px/1.5 ui-monospace,monospace;color:#7f1d1d;white-space:pre-wrap;overflow-wrap:anywhere}
</style></head>
<body><div id="artifact-mermaid"></div>
<script src="${PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX}mermaid"></script>
<script>(function(){
if(typeof mermaid==="undefined")return;
mermaid.initialize({startOnLoad:false});
var host=document.getElementById("artifact-mermaid");
mermaid.render("artifact-diagram",${jsLiteral(source)}).then(function(result){
  host.innerHTML=result.svg;
  var svg=host.querySelector("svg");
  var naturalWidth=svg&&svg.viewBox&&svg.viewBox.baseVal.width;
  if(naturalWidth){svg.style.maxWidth="none";svg.style.width=naturalWidth+"px";}
${TOP_DOWN_MERMAID_RE.test(source) ? FIRST_VIEW_SCROLL : ""}}).catch(function(error){
  host.textContent="";
  var pre=document.createElement("pre");
  pre.setAttribute("role","alert");
  pre.textContent=String(error&&error.message?error.message:error);
  host.appendChild(pre);
});
})();</script></body></html>`;

/** An SVG artifact is usually a labelled chart or diagram, not a photo, so it
 * gets the same natural-size-and-scroll treatment as a Mermaid diagram:
 * `max-width:100%` scaled a 2000px drawing into the frame and rendered its
 * 12px labels at 5px, with nothing to scroll because nothing overflowed.
 *
 * What "natural size" is depends on what the author declared:
 * - an absolute `width` (`2000`, `40rem`) is the author's own size and is left
 *   alone — it simply overflows now instead of being shrunk;
 * - no `width`, or a percentage one, resolves to 100% of the frame, which is
 *   the defect: those take the viewBox width, the only size the author stated;
 * - no viewBox and no width keeps the CSS default size, there being nothing to
 *   restore.
 *
 * The old `justify-content:center` is gone with it. Centring an overflowing
 * flex item puts its left edge out of reach of any scrollbar, and a small
 * picture sitting at the padding looks the same here as a small diagram does
 * in the Mermaid frame. */
const svgDocument = (source: string): string => `<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{margin:0}
body{padding:16px;background:#fff;overflow:auto}
svg{height:auto}
</style></head><body>${source}
<script>(function(){
var svg=document.querySelector("svg");
if(!svg)return;
var declared=svg.getAttribute("width");
var natural=svg.viewBox&&svg.viewBox.baseVal.width;
if(natural&&(!declared||/%\\s*$/.test(declared)))svg.style.width=natural+"px";
})();</script></body></html>`;

/** The renderable document for an artifact: html artifacts are documents
 * already, mermaid and svg get a minimal host page. */
export const asArtifactDocument = (
  content: string,
  kind: PlaygroundArtifactKind,
): string => {
  if (kind === "mermaid") return mermaidDocument(content);
  if (kind === "svg") return svgDocument(content);
  return content;
};

/** Inserts `head` as the first children of the document's `<head>`, creating
 * the head (or a whole document scaffold) when the artifact omits it. */
const withHeadPrefix = (doc: string, headPrefix: string): string => {
  if (HEAD_OPEN_RE.test(doc)) {
    return doc.replace(HEAD_OPEN_RE, (open) => `${open}${headPrefix}`);
  }
  if (HTML_OPEN_RE.test(doc)) {
    return doc.replace(
      HTML_OPEN_RE,
      (open) => `${open}<head>${headPrefix}</head>`,
    );
  }
  return `<!doctype html><html><head>${headPrefix}</head><body>${doc}</body></html>`;
};

/**
 * Builds the `srcdoc` document for the artifact iframe: the proven CSP as the
 * first `<head>` child, the in-frame guard for a failed library or a blocked
 * resource, bundled-library tokens
 * rewritten to their served URLs, and any CSP the artifact shipped removed.
 */
export const buildArtifactSrcdoc = ({
  content,
  kind,
  origin,
  libraryErrorMessage,
  resourceBlockedMessage,
}: BuildArtifactSrcdocOptions): string => {
  const doc = asArtifactDocument(content, kind).replace(
    ARTIFACT_CSP_META_RE,
    "",
  );
  const tokens = extractArtifactLibTokens(doc);
  const expectedGlobals = tokens.known.map(
    (name) => PLAYGROUND_ARTIFACT_LIBS[name].global,
  );
  const headPrefix =
    `<meta http-equiv="Content-Security-Policy" content="${playgroundArtifactCsp(origin)}">` +
    guardScript({
      expectedGlobals,
      hasUnknownLib: tokens.unknown.length > 0,
      libraryErrorMessage,
      resourceBlockedMessage,
    });
  return replaceArtifactLibTokens(withHeadPrefix(doc, headPrefix), origin);
};
