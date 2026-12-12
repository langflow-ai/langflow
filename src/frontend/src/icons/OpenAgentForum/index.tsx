import { forwardRef } from "react";
import OpenAgentForumIcon from "./OpenAgentForum";

const OpenAgentForum = forwardRef<
  SVGSVGElement,
  React.SVGProps<SVGSVGElement>
>((props, ref) => <OpenAgentForumIcon ref={ref} {...props} />);

export default OpenAgentForum;
