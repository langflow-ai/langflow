import { forwardRef, type SVGProps } from "react";
import FarazSMS from "./FarazSMS";

type FarazSMSIconProps = SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const FarazSMSIcon = forwardRef<SVGSVGElement, FarazSMSIconProps>(
  ({ isDark: _isDark, ...props }, ref) => <FarazSMS ref={ref} {...props} />,
);
