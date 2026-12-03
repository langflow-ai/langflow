/**
 * Keyed lists, indexed by item key for one apply call: the editor's copy of
 * the engine's `lfx.services.flow_operations.keyed_lists`.
 *
 * Outputs, tool actions and table rows are lists whose items carry a key: an
 * output's `name`, a tool action's first tag, a row's `__id__`. A write finds its
 * item through an index instead of scanning the list, and building the index
 * checks the list once: every item has a unique key and a numeric `__pos__`.
 *
 * Every list's order is given by position and key. A new item is appended,
 * and the last item takes the slot of an item that is removed.
 *
 * The index maps keys to slots rather than to items, since writes replace the
 * items they pass through with copies of their own.
 */

import { isRowPosition } from "./canonical";
import { type KeyedList, keyOf } from "./schema";

type JsonObject = Record<string, unknown>;

export class ListIndex {
  readonly slots = new Map<string, number>();
  private positionsChecked = false;

  constructor(
    readonly list: KeyedList,
    readonly items: unknown[],
    context: string,
    invalid: (message: string) => Error,
    private readonly strict: boolean,
  ) {
    items.forEach((item, slot) => {
      const key = this.requireKey(item, context, invalid);
      if (this.slots.has(key))
        throw invalid(`${context}: two items have the key ${key}`);
      this.slots.set(key, slot);
    });
  }

  /** Check positional rules when a write selects an item in the list. */
  requirePositions(context: string, invalid: (message: string) => Error): void {
    if (!this.strict || this.positionsChecked) return;
    for (const item of this.items) this.requirePosition(item, context, invalid);
    this.positionsChecked = true;
  }

  requireKey(
    item: unknown,
    context: string,
    invalid: (message: string) => Error,
  ): string {
    const key = keyOf(this.list, item);
    if (!key)
      throw invalid(
        `${context}: every item of this list needs a non-empty string key`,
      );
    return key;
  }

  /** Check that an item carries a finite numeric position. */
  requirePosition(
    item: unknown,
    context: string,
    invalid: (message: string) => Error,
  ): void {
    if (this.strict && !this.hasPosition(item))
      throw invalid(
        `${context}: a list item's ${this.list.position} must be a finite number`,
      );
  }

  private hasPosition(item: unknown): boolean {
    return isRowPosition((item as JsonObject)[this.list.position]);
  }

  /** Append an item whose key is not in the list yet. */
  add(item: unknown, context: string, invalid: (message: string) => Error) {
    const key = this.requireKey(item, context, invalid);
    this.requirePosition(item, context, invalid);
    this.slots.set(key, this.items.length);
    this.items.push(item);
  }

  /** Remove the item with `key`, which must exist, and return it. */
  remove(key: string): unknown {
    const slot = this.slots.get(key)!;
    this.slots.delete(key);
    const item = this.items[slot];
    if (this.hasPosition(item)) {
      const last = this.items.pop();
      if (slot < this.items.length) {
        this.items[slot] = last;
        this.slots.set(keyOf(this.list, last)!, slot);
      }
    } else {
      this.items.splice(slot, 1);
      for (let index = slot; index < this.items.length; index++) {
        this.slots.set(keyOf(this.list, this.items[index])!, index);
      }
    }
    return item;
  }

  /** Replace the item with `key` by `item`, which carries the same key. */
  replace(
    key: string,
    item: unknown,
    context: string,
    invalid: (message: string) => Error,
  ): unknown {
    this.requirePosition(item, context, invalid);
    const slot = this.slots.get(key)!;
    const old = this.items[slot];
    this.items[slot] = item;
    return old;
  }
}
