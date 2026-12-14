import { forwardRef } from "react";
import OpenAgentForumSvg from "./OpenAgentForum";

const OpenAgentForum = forwardRef<
  SVGSVGElement,
  React.SVGProps<SVGSVGElement>
>((props, ref) => <OpenAgentForumSvg ref={ref} {...props} />);

export default OpenAgentForum;

export const OpenAgentForumIcon = OpenAgentForum;
