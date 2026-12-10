import { render } from "@testing-library/react";
import { SidebarMenu, SidebarProvider } from "@/components/ui/sidebar";
import { axe } from "@/utils/a11y-test";
import {
  RESTRICTED_INTEGRATIONS_GROUP,
  RestrictedIntegrationsGroup,
} from "../RestrictedIntegrationsGroup";

// The real tooltip, which the global setup replaces with its children, so
// the reason a keyboard user sees and the trigger's attributes are tested.
jest.mock("@/components/common/shadTooltipComponent", () =>
  jest.requireActual("@/components/common/shadTooltipComponent"),
);

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span aria-hidden="true">{name}</span>
  ),
}));

function renderInSidebar(openCategories: string[]) {
  return render(
    <SidebarProvider>
      <SidebarMenu>
        <RestrictedIntegrationsGroup
          providers={[
            {
              provider_id: "jira",
              display_name: "Jira Cloud",
              icon: "Jira",
              reason: "organization_policy",
            },
          ]}
          openCategories={openCategories}
          setOpenCategories={jest.fn()}
          handleKeyDownInput={jest.fn()}
        />
      </SidebarMenu>
    </SidebarProvider>,
  );
}

describe("RestrictedIntegrationsGroup accessibility", () => {
  it("should_render_li_as_the_direct_child_of_the_sidebar_menu_ul", () => {
    const { container } = renderInSidebar([]);

    const ul = container.querySelector("ul");
    expect(ul).not.toBeNull();
    expect(ul!.children).toHaveLength(1);
    expect(ul!.children[0].tagName).toBe("LI");
  });

  it("should_have_no_axe_violations_when_collapsed", async () => {
    const { container } = renderInSidebar([]);

    expect(await axe(container)).toHaveNoViolations();
  });

  it("should_have_no_axe_violations_when_expanded", async () => {
    const { container } = renderInSidebar([RESTRICTED_INTEGRATIONS_GROUP]);

    expect(await axe(container)).toHaveNoViolations();
  });
});
