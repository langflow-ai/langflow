const Automatio = (props) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="60 52 396 396"
    {...props}
  >
    <defs>
      <linearGradient
        id="automatio-left"
        x1="270"
        y1="105"
        x2="120"
        y2="395"
        gradientUnits="userSpaceOnUse"
      >
        <stop stopColor="#D3F3FF" />
        <stop offset=".35" stopColor="#A9B8FF" />
        <stop offset=".68" stopColor="#9A3DFB" />
        <stop offset="1" stopColor="#8A00F5" />
      </linearGradient>
      <linearGradient
        id="automatio-right"
        x1="290"
        y1="140"
        x2="410"
        y2="395"
        gradientUnits="userSpaceOnUse"
      >
        <stop stopColor="#5A0CF5" />
        <stop offset=".38" stopColor="#F01FE6" />
        <stop offset=".7" stopColor="#FF8CB4" />
        <stop offset="1" stopColor="#FFC7A6" />
      </linearGradient>
    </defs>
    <path
      fill="url(#automatio-right)"
      d="M302 118 308 127 442 380c5 10-2 19-12 19h-58c-12 0-22-6-28-17l-84-160-8-6z"
    />
    <path
      fill="url(#automatio-left)"
      d="M243 100h30c15 0 28 9 35 27L172 382c-6 11-16 17-28 17H84c-10 0-16-9-11-19L207 122c7-14 20-22 36-22z"
    />
  </svg>
);

export default Automatio;
