import { useTranslation } from "react-i18next";
import { cn } from "@/utils/utils";

export const projectNameTakenMessageId = (projectId: string) =>
  `input-project-${projectId}-name-taken`;

// Rendered under the project row rather than inside it: the row is a button
// with overflow hidden, so anything positioned below the input gets clipped.
//
// The region stays mounted for the whole rename and only its text changes, so
// screen readers announce it politely as a status update instead of an alert
// that interrupts typing each time the name becomes a duplicate again.
export const ProjectNameTakenMessage = ({
  projectId,
  nameTaken,
}: {
  projectId: string;
  nameTaken: boolean;
}) => {
  const { t } = useTranslation();

  return (
    <span
      id={projectNameTakenMessageId(projectId)}
      role="status"
      data-testid="input-project-name-taken"
      className={cn(
        "block px-2 text-xs font-medium text-destructive",
        nameTaken && "pb-1",
      )}
    >
      {nameTaken ? t("sidebar.projectNameAlreadyExists") : null}
    </span>
  );
};
