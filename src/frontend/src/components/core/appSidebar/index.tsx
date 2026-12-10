import { type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { useGetAgents } from "@/controllers/API/queries/agents";
import CustomAccountMenu from "@/customization/components/custom-AccountMenu";
import CustomHeaderLogo from "@/customization/components/custom-header-logo";
import { CustomLink } from "@/customization/components/custom-link";
import { CustomOrgSelector } from "@/customization/components/custom-org-selector";
import {
  ENABLE_FILE_MANAGEMENT,
  ENABLE_KNOWLEDGE_BASES,
} from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useIsMobile } from "@/hooks/use-mobile";
import DeleteConfirmationModal from "@/modals/deleteConfirmationModal";
import AgentAvatar from "@/pages/AgentsPage/components/agent-avatar";
import type { FolderType } from "@/pages/MainPage/entities";
import { useSettingsSidebarItems } from "@/pages/SettingsPage/use-settings-sidebar-items";
import { useFolderStore } from "@/stores/foldersStore";
import { getProjectDisplayName } from "@/utils/project-display-name";
import { cn } from "@/utils/utils";
import { useProjectActions } from "./use-project-actions";

const SECTION_STATE_KEY = "langflow.appSidebar.sections";

function useSectionState() {
  const [open, setOpen] = useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem(SECTION_STATE_KEY) ?? "{}");
    } catch {
      return {};
    }
  });
  const toggle = (key: string) =>
    setOpen((current) => {
      const next = { ...current, [key]: !(current[key] ?? true) };
      localStorage.setItem(SECTION_STATE_KEY, JSON.stringify(next));
      return next;
    });
  return { isOpen: (key: string) => open[key] ?? true, toggle };
}

function NavItem({
  icon,
  label,
  active,
  onClick,
  testId,
}: {
  icon: string;
  label: string;
  active: boolean;
  onClick: () => void;
  testId: string;
}) {
  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        size="md"
        isActive={active}
        onClick={onClick}
        className="gap-2.5 text-sm"
        data-testid={testId}
      >
        <ForwardedIconComponent name={icon} className="h-4 w-4" />
        <span className="truncate">{label}</span>
      </SidebarMenuButton>
    </SidebarMenuItem>
  );
}

function Section({
  id,
  title,
  open,
  onToggle,
  actions,
  children,
}: {
  id: string;
  title: string;
  open: boolean;
  onToggle: () => void;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="mt-5" data-testid={`app-sidebar-section-${id}`}>
      <div className="group/section flex h-7 items-center justify-between px-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          data-testid={`app-sidebar-toggle-${id}`}
        >
          {title}
          <ForwardedIconComponent
            name="ChevronDown"
            className={cn(
              "h-3.5 w-3.5 transition-transform",
              !open && "-rotate-90",
            )}
          />
        </button>
        <div className="flex items-center gap-0.5 opacity-70 transition-opacity group-hover/section:opacity-100">
          {actions}
        </div>
      </div>
      {open && <SidebarMenu className="mt-1 gap-0.5">{children}</SidebarMenu>}
    </section>
  );
}

function IconAction({
  icon,
  label,
  onClick,
  testId,
}: {
  icon: string;
  label: string;
  onClick: () => void;
  testId: string;
}) {
  return (
    <ShadTooltip content={label} side="right">
      <button
        type="button"
        onClick={onClick}
        aria-label={label}
        data-testid={testId}
        className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
      >
        <ForwardedIconComponent name={icon} className="h-3.5 w-3.5" />
      </button>
    </ShadTooltip>
  );
}

function ProjectItem({
  folder,
  active,
  onOpen,
  onRename,
  onDownload,
  onDelete,
}: {
  folder: FolderType;
  active: boolean;
  onOpen: () => void;
  onRename: (name: string) => void;
  onDownload: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(folder.name);
  const inputRef = useRef<HTMLInputElement>(null);
  const label = getProjectDisplayName(folder, t);

  useEffect(() => {
    if (editing) {
      setName(folder.name);
      requestAnimationFrame(() => inputRef.current?.select());
    }
  }, [editing, folder.name]);

  const commit = () => {
    setEditing(false);
    onRename(name);
  };

  return (
    <SidebarMenuItem className="group/project">
      {editing ? (
        <input
          ref={inputRef}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key === "Enter") commit();
            if (event.key === "Escape") setEditing(false);
          }}
          aria-label={t("shell.renameProject")}
          className="h-8 w-full rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-1 focus-visible:ring-ring"
          data-testid={`app-sidebar-project-input-${folder.id}`}
        />
      ) : (
        <SidebarMenuButton
          size="md"
          isActive={active}
          onClick={onOpen}
          onDoubleClick={() => setEditing(true)}
          className="gap-2.5 pr-8 text-sm"
          data-testid={`app-sidebar-project-${folder.id}`}
        >
          <ForwardedIconComponent
            name={active ? "FolderOpen" : "Folder"}
            className="h-4 w-4"
          />
          <span className="truncate">{label}</span>
        </SidebarMenuButton>
      )}
      {!editing && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              aria-label={t("shell.projectOptions", { name: label })}
              className="absolute right-1 top-1 flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground opacity-0 hover:bg-background hover:text-foreground focus-visible:opacity-100 group-hover/project:opacity-100 data-[state=open]:opacity-100"
              data-testid={`app-sidebar-project-menu-${folder.id}`}
            >
              <ForwardedIconComponent name="Ellipsis" className="h-3.5 w-3.5" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent side="right" align="start" className="w-44">
            <DropdownMenuItem onSelect={() => setEditing(true)}>
              <ForwardedIconComponent
                name="SquarePen"
                className="mr-2 h-4 w-4"
              />
              {t("shell.rename")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={onDownload}>
              <ForwardedIconComponent
                name="Download"
                className="mr-2 h-4 w-4"
              />
              {t("shell.download")}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={onDelete}
              className="text-destructive focus:text-destructive"
            >
              <ForwardedIconComponent name="Trash2" className="mr-2 h-4 w-4" />
              {t("shell.delete")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </SidebarMenuItem>
  );
}

// Where "Back" from settings returns to: the last app page visited.
let lastAppPath = "/";

function SettingsNav({ path }: { path: string }) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const items = useSettingsSidebarItems();
  return (
    <nav aria-label={t("settings.nav.label")}>
      <SidebarMenu className="gap-0.5">
        <NavItem
          icon="ArrowLeft"
          label={t("shell.backToApp")}
          active={false}
          onClick={() => navigate(lastAppPath)}
          testId="app-sidebar-settings-back"
        />
      </SidebarMenu>
      <p className="mt-5 flex h-7 items-center px-2 text-xs font-medium text-muted-foreground">
        {t("settings.title")}
      </p>
      <SidebarMenu className="mt-1 gap-0.5">
        {items.map((item) => (
          <SidebarMenuItem key={item.href ?? item.title}>
            <SidebarMenuButton
              asChild
              size="md"
              isActive={
                item.href
                  ? path.endsWith(item.href) || path.includes(`${item.href}/`)
                  : false
              }
              className="h-auto min-h-8 gap-2.5 py-1.5 text-sm"
            >
              <CustomLink
                to={item.href!}
                replace
                data-testid={`sidebar-nav-${item.title}`}
              >
                {item.icon}
                <div className="min-w-0 break-words leading-tight">
                  {item.title}
                </div>
              </CustomLink>
            </SidebarMenuButton>
          </SidebarMenuItem>
        ))}
      </SidebarMenu>
    </nav>
  );
}

/**
 * The app's one navigation column, in the spirit of chat apps: talk to the
 * platform, see what runs on its own, manage agents, browse projects, and pick
 * up a conversation with any agent.
 */
export default function AppSidebar() {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const { pathname } = useLocation();
  const isMobile = useIsMobile({ maxWidth: 1024 });
  const sections = useSectionState();
  const folders = useFolderStore((state) => state.folders);
  const myCollectionId = useFolderStore((state) => state.myCollectionId);
  const { data: agents = [] } = useGetAgents();
  const [folderToDelete, setFolderToDelete] = useState<FolderType | null>(null);
  const projects = useProjectActions({
    onCreated: (id) => navigate(`/all/folder/${id}`),
  });

  const path = pathname.replace(/\/+$/, "");
  const inSettings = /\/settings(\/|$)/.test(path);
  useEffect(() => {
    if (!inSettings) lastAppPath = pathname;
  }, [inSettings, pathname]);
  const is = (prefix: string) =>
    path === prefix || path.endsWith(prefix) || path.includes(`${prefix}/`);
  const onFlowsHome = /\/(flows|all|components|mcp)$/.test(path);
  const projectActive = (id: string) =>
    path.includes(`/folder/${id}`) || (onFlowsHome && id === myCollectionId);
  const agentActive = (id: string) => path.endsWith(`/agents/${id}`);

  return (
    <>
      <Sidebar
        collapsible={isMobile ? "offcanvas" : "none"}
        className="border-r border-border/40 bg-muted/20"
        data-testid="app-sidebar"
      >
        <SidebarHeader className="flex-row items-center gap-1 px-3 pb-1 pt-3">
          <button
            type="button"
            onClick={() => navigate("/")}
            aria-label={t("header.home")}
            className="flex h-8 w-8 items-center justify-center rounded-md hover:bg-muted"
            data-testid="app-sidebar-home"
          >
            <CustomHeaderLogo className="h-5 w-5" />
          </button>
          <CustomOrgSelector />
        </SidebarHeader>
        <SidebarContent className="gap-0 overflow-y-auto px-2 py-2">
          {inSettings ? (
            <SettingsNav path={path} />
          ) : (
            <>
              <SidebarMenu className="gap-0.5">
                <NavItem
                  icon="SquarePen"
                  label={t("shell.newChat")}
                  active={is("/chat")}
                  onClick={() =>
                    navigate("/chat", { state: { fresh: Date.now() } })
                  }
                  testId="app-sidebar-new-chat"
                />
                <NavItem
                  icon="CalendarClock"
                  label={t("shell.scheduled")}
                  active={is("/scheduled")}
                  onClick={() => navigate("/scheduled")}
                  testId="app-sidebar-scheduled"
                />
                <NavItem
                  icon="Bot"
                  label={t("shell.agents")}
                  active={path.endsWith("/agents")}
                  onClick={() => navigate("/agents")}
                  testId="app-sidebar-agents"
                />
              </SidebarMenu>

              <Section
                id="projects"
                title={t("shell.projects")}
                open={sections.isOpen("projects")}
                onToggle={() => sections.toggle("projects")}
                actions={
                  <>
                    <IconAction
                      icon="Upload"
                      label={t("shell.importProject")}
                      onClick={projects.importFiles}
                      testId="app-sidebar-import-project"
                    />
                    <IconAction
                      icon="Plus"
                      label={t("shell.newProject")}
                      onClick={projects.create}
                      testId="app-sidebar-new-project"
                    />
                  </>
                }
              >
                {folders.map((folder) => (
                  <ProjectItem
                    key={folder.id}
                    folder={folder}
                    active={projectActive(folder.id!)}
                    onOpen={() => navigate(`/all/folder/${folder.id}`)}
                    onRename={(name) => projects.rename(folder, name)}
                    onDownload={() => projects.download(folder)}
                    onDelete={() => setFolderToDelete(folder)}
                  />
                ))}
              </Section>

              <Section
                id="messages"
                title={t("shell.messages")}
                open={sections.isOpen("messages")}
                onToggle={() => sections.toggle("messages")}
                actions={
                  <IconAction
                    icon="Plus"
                    label={t("shell.newAgent")}
                    onClick={() =>
                      navigate("/chat", {
                        state: { fresh: Date.now(), intent: "agent" },
                      })
                    }
                    testId="app-sidebar-new-agent"
                  />
                }
              >
                {agents.length === 0 && (
                  <p className="px-2 py-1.5 text-xs text-muted-foreground">
                    {t("shell.noAgents")}
                  </p>
                )}
                {agents.map((agent) => (
                  <SidebarMenuItem key={agent.id}>
                    <SidebarMenuButton
                      size="md"
                      isActive={agentActive(agent.id)}
                      onClick={() => navigate(`/agents/${agent.id}`)}
                      className="gap-2.5 text-sm"
                      data-testid={`app-sidebar-agent-${agent.id}`}
                    >
                      <AgentAvatar
                        seed={agent.id}
                        picture={agent.avatar_picture}
                        size={22}
                      />
                      <span className="truncate">{agent.display_name}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                ))}
              </Section>
            </>
          )}
        </SidebarContent>

        <SidebarFooter className="gap-1 px-2 pb-3 pt-2">
          {ENABLE_FILE_MANAGEMENT && !inSettings && (
            <SidebarMenu className="gap-0.5">
              {ENABLE_KNOWLEDGE_BASES && (
                <NavItem
                  icon="Library"
                  label={t("sidebar.knowledge")}
                  active={is("/assets/knowledge-bases")}
                  onClick={() => navigate("/assets/knowledge-bases")}
                  testId="app-sidebar-knowledge"
                />
              )}
              <NavItem
                icon="File"
                label={t("sidebar.myFiles")}
                active={is("/assets/files")}
                onClick={() => navigate("/assets/files")}
                testId="app-sidebar-files"
              />
            </SidebarMenu>
          )}
          <CustomAccountMenu variant="sidebar" />
        </SidebarFooter>
      </Sidebar>

      {folderToDelete && (
        <DeleteConfirmationModal
          open={!!folderToDelete}
          setOpen={(open) => !open && setFolderToDelete(null)}
          onConfirm={() => {
            const deleting = folderToDelete;
            setFolderToDelete(null);
            projects.remove(deleting, () => {
              if (projectActive(deleting.id!)) navigate("/all");
            });
          }}
          description={t("deleteModal.folder")}
          note={t("deleteModal.noteFolderContents")}
        >
          <></>
        </DeleteConfirmationModal>
      )}
    </>
  );
}
