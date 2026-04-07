/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    'miniprogram/**/*.{wxml,ts,js}',
  ],
  corePlugins: {
    preflight: false,
    container: false,
  },
};
