const ReplyNodes = (props) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="0 0 512 512"
    {...props}
  >
    <rect width="512" height="512" rx="112" fill="#A2D98A" />
    <circle cx="256" cy="256" r="64" fill="#223835" />
    <g stroke="#223835" strokeWidth="14" strokeLinecap="round">
      <line x1="256" y1="256" x2="128" y2="128" />
      <line x1="256" y1="256" x2="384" y2="128" />
      <line x1="256" y1="256" x2="128" y2="384" />
      <line x1="256" y1="256" x2="384" y2="384" />
    </g>
    <circle cx="128" cy="128" r="22" fill="#223835" />
    <circle cx="384" cy="128" r="22" fill="#223835" />
    <circle cx="128" cy="384" r="22" fill="#223835" />
    <circle cx="384" cy="384" r="22" fill="#223835" />
  </svg>
);

export default ReplyNodes;
