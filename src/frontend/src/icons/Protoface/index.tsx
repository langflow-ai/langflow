import React, { forwardRef } from "react";
import { useDarkStore } from "@/stores/darkStore";

const logo =
  "data:image/png;base64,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";

type ProtofaceIconProps = React.SVGProps<SVGSVGElement> & {
  isDark?: boolean;
};

export const ProtofaceIcon = forwardRef<SVGSVGElement, ProtofaceIconProps>(
  ({ isDark, ...props }, ref) => {
    const storedDark = useDarkStore((state) => state.dark);
    const dark = isDark ?? storedDark;
    return (
      <svg
        ref={ref}
        viewBox="0 0 64 64"
        xmlns="http://www.w3.org/2000/svg"
        {...props}
      >
        <image
          href={logo}
          width="64"
          height="64"
          style={{ filter: dark ? "invert(1)" : undefined }}
        />
      </svg>
    );
  },
);
