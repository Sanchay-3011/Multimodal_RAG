/** Large curves behind the page. Glass only looks like glass with shapes behind it. */
export function Wallpaper() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 1600 1000"
      preserveAspectRatio="xMidYMid slice"
      className="wallpaper pointer-events-none fixed inset-0 -z-10 h-full w-full"
    >
      <defs>
        {["a", "b", "c", "d"].map((name) => (
          <linearGradient key={name} id={`wall-${name}`} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor={`var(--wall-${name}1)`} />
            <stop offset="1" stopColor={`var(--wall-${name}2)`} />
          </linearGradient>
        ))}
      </defs>
      <rect width="1600" height="1000" fill="url(#wall-a)" />
      <path d="M-80 640C240 380 420 760 820 560S1330 120 1700 250V1100H-80Z" fill="url(#wall-b)" />
      <path d="M-80 830C260 610 560 960 940 740S1420 430 1700 520V1100H-80Z" fill="url(#wall-c)" />
      <path d="M-80 980C330 780 650 1090 1060 890S1480 690 1700 730V1100H-80Z" fill="url(#wall-d)" />
      <circle cx="235" cy="205" r="150" fill="url(#wall-d)" />
    </svg>
  );
}
