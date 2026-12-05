const Fidem = (props) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    width="1em"
    height="1em"
    fill="none"
    viewBox="0 0 64 64"
    {...props}
  >
    <rect x="1" y="1" width="62" height="62" rx="15" fill="#0E1433" />
    <g transform="translate(3.2 4.8) scale(.9)">
      <path
        fill="#FFF"
        d="M20 52.5V34h-7v-8h7v-4.2C20 12.9 26 7.5 35.1 7.5H45v8H35.8c-5.2 0-7.8 2.8-7.8 7.1V26h6l6.2 5.3L49 21.7l5.9 5.4-14 15.1L31.9 34H28v18.5Z"
      />
    </g>
  </svg>
);

export default Fidem;
