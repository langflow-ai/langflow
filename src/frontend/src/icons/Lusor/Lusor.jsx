import { useId } from "react";

const SvgLusor = ({ isDark = false, ...props }) => {
  const gradientId = useId();

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width="1em"
      height="1em"
      fill="none"
      viewBox="-1.998 -1.438 15.983 15.983"
      {...props}
    >
      <defs>
        <linearGradient
          id={gradientId}
          gradientUnits="objectBoundingBox"
          x1="0.1"
          y1="-0.06"
          x2="0.11"
          y2="1.17"
        >
          <stop offset="0" stopColor={isDark ? "#FFFFFF" : "#000000"} />
          <stop offset="0.6" stopColor={isDark ? "#D4D4D4" : "#303030"} />
          <stop offset="1" stopColor={isDark ? "#A3A3A3" : "#7A7A7A"} />
        </linearGradient>
      </defs>
      <path
        d="M4.392 0.000C4.392 0.000 10.439 0.000 10.439 0.000C10.439 0.000 3.775 7.807 3.775 7.807C3.775 7.807 11.126 7.843 11.126 7.843C11.126 7.843 7.380 12.401 7.380 12.401C7.380 12.401 5.582 12.401 5.033 12.401C3.999 12.401 3.309 12.301 2.661 11.616C2.013 10.930 2.274 9.772 2.504 9.312C2.734 8.852 3.442 8.196 3.775 7.807C3.775 7.807 2.355 7.891 1.699 7.703C1.044 7.515 0.435 7.141 0.171 6.474C-0.207 5.518 0.114 4.913 0.435 4.484C0.833 3.949 2.044 2.644 2.044 2.644C3.763 0.716 4.392 0.000 4.392 0.000Z"
        fillRule="nonzero"
        fill={`url(#${gradientId})`}
      />
    </svg>
  );
};

export default SvgLusor;
