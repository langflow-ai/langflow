/**
 * Keeps an Escape that closes a Run data overlay from also closing the panel.
 *
 * The canvas unselects every component on Escape through a hotkey that
 * listens on the document in the bubble phase (`SelectionMenu`), and an
 * unselected component takes the inspection panel with it. Radix handles
 * Escape on the document in the capture phase, so stopping the event there
 * keeps it from that hotkey: the overlay closes, the panel stays, and focus
 * returns to the control that opened the overlay.
 *
 * Pass it as `onEscapeKeyDown` on Radix overlay content. Radix still closes
 * the overlay, because the default is left alone.
 */
export function keepSelectionOnEscape(event: KeyboardEvent): void {
  event.stopPropagation();
}
