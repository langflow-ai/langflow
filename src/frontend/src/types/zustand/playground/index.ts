export type PlaygroundStoreType = {
  isPlayground: boolean;
  setIsPlayground: (isPlayground: boolean) => void;
  isFullscreen: boolean;
  toggleFullscreen: () => void;
  setIsFullscreen: (isFullscreen: boolean) => void;
  isOpen: boolean;
  setIsOpen: (isOpen: boolean) => void;
  /** Why the last send in a flow's chat failed with nothing in the chat to show it; null once dismissed or sent again. */
  runError: { flowId: string; message: string } | null;
  setRunError: (runError: { flowId: string; message: string } | null) => void;
  reset: () => void;
};
