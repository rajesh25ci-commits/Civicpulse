/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        civic: {
          DEFAULT: '#1E3A8A',
          dark: '#172554',
          light: '#EFF6FF',
        },
      },
    },
  },
  plugins: [],
};
