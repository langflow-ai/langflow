import { forwardRef, type SVGProps } from "react";

type SitelasIconProps = SVGProps<SVGSVGElement> & { isDark?: boolean };

// The Sitelas mark (sitelas.svg): two stacked diamonds on a rounded tile. The tile
// is black on light backgrounds and turns white, with black diamonds, on dark ones
// so it does not disappear into a dark sidebar.
export const SitelasIcon = forwardRef<SVGSVGElement, SitelasIconProps>(
  ({ isDark, ...props }, ref) => {
    const tile = isDark ? "#FFFFFF" : "#000000";
    const mark = isDark ? "#000000" : "#FFFFFF";
    return (
      <svg
        ref={ref}
        xmlns="http://www.w3.org/2000/svg"
        width="1em"
        height="1em"
        viewBox="0 0 512 512"
        {...props}
      >
        <rect width="512" height="512" rx="108" fill={tile} />
        <path d="M256 64L416 192L256 320L96 192Z" fill={mark} opacity="0.95" />
        <path d="M256 192L416 320L256 448L96 320Z" fill={mark} opacity="0.65" />
      </svg>
    );
  },
);

export default SitelasIcon;
