const Qstate = (props) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="0 0 64 64"
    {...props}
  >
    <rect width="64" height="64" rx="12" fill="#0A0B0F" />
    <g stroke="#F2EDE4" strokeWidth="2.5">
      <circle cx="30" cy="30" r="15" />
      <line x1="40" y1="40" x2="51" y2="51" />
    </g>
    <rect x="25" y="25" width="10" height="10" fill="#E8613F" />
    <rect x="47" y="47" width="9" height="9" fill="#E8613F" />
  </svg>
);

export default Qstate;
