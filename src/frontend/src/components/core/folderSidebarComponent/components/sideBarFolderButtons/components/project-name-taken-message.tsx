import { useTranslation } from "react-i18next";

export const projectNameTakenMessageId = (projectId: string) =>
  `input-project-${projectId}-name-taken`;

// Rendered under the project row rather than inside it: the row is a button
// with overflow hidden, so anything positioned below the input gets clipped.
export const ProjectNameTakenMessage = ({
  projectId,
}: {
  projectId: string;
}) => {
  const { t } = useTranslation();

  return (
    <span
      id={projectNameTakenMessageId(projectId)}
      role="alert"
      data-testid="input-project-name-taken"
      className="block px-2 pb-1 text-xs font-medium text-destructive"
    >
      {t("sidebar.projectNameAlreadyExists")}
    </span>
  );
};
