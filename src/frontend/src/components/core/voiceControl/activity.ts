const BY_TOOL: Record<string, string> = {
  go_to_page: "voiceControl.activity.opening",
  look_at_screen: "voiceControl.activity.looking",
  click: "voiceControl.activity.clicking",
  type_text: "voiceControl.activity.typing",
  scroll: "voiceControl.activity.looking",
  create_flow: "voiceControl.activity.creating",
  create_flow_from_spec: "voiceControl.activity.creating",
  use_starter_project: "voiceControl.activity.creating",
  duplicate_flow: "voiceControl.activity.creating",
  add_component: "voiceControl.activity.editing",
  remove_component: "voiceControl.activity.editing",
  configure_component: "voiceControl.activity.editing",
  connect_components: "voiceControl.activity.editing",
  disconnect_components: "voiceControl.activity.editing",
  layout_flow: "voiceControl.activity.editing",
  rename_flow: "voiceControl.activity.editing",
  delete_flow: "voiceControl.activity.editing",
};

/** The translation key that says what a tool call is doing. */
export function activityKey(
  tool: string,
  args: Record<string, unknown>,
): string {
  if (tool === "canvas") {
    return args.action === "run"
      ? "voiceControl.activity.running"
      : "voiceControl.activity.editing";
  }
  return BY_TOOL[tool] ?? "voiceControl.activity.reading";
}
