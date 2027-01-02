export const ORB_ID = "voice-control-orb";

/** Hands the keyboard to the orb when the control that had it is gone. */
export const focusOrb = () => document.getElementById(ORB_ID)?.focus();
