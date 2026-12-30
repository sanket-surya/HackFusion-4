# Resolve frontend

A responsive, frontend-only public grievance portal built with React, Vite, Tailwind CSS, React Router, i18next and Lucide.

## Run locally

Use Node.js 20.19+ or 22.12+.

~~~sh
npm install
npm run dev
~~~

Open the address printed by Vite. The shared demo entry is at `/`, the citizen portal at `/citizen`, and the officer portal at `/officer`.

## Build and test

~~~sh
npm run build
npm run preview
npm test
~~~

For browser smoke tests, start the development server and run `node tests/browser.mjs`. Install a Playwright Chromium browser with `npx playwright install chromium`, or set `BROWSER_PATH` to an installed Chromium executable. Set `TEST_URL` to test a different server address.

To verify the production offline and evidence flows, start `npm run preview -- --port 4173` after building, then run `node tests/flows.mjs`.

## Demo behavior

- Complaints, drafts, queue entries, decisions and policy history are stored in the browser's local storage. Selected evidence files are stored in IndexedDB on the same device.
- Submission, synchronization, AI suggestions, translations of sample complaints and officer actions are simulated. No government service or AI backend is connected. Browser speech recognition, when available, is provided by the browser or device.
- The shared entry screen provides demo navigation only. It does not authenticate users or restrict direct access to either portal.
- The production build registers a service worker to cache the app shell for offline use after the first successful online visit. Service workers require HTTPS or localhost. The Vite development server does not register one.
- The interface includes English, Marathi and Hindi. Translation files live in `src/locales`. User-entered text remains in its original language.
- The area map and repair illustrations are illustrative demo assets. Policy changes and version-dependent form requirements apply locally.

## Structure

- `src/Citizen.jsx` and `src/Officer.jsx` contain the portal screens.
- `src/components.jsx` contains shared UI.
- `src/services` contains mock data, local suggestions and attachment storage.
- `src/store.jsx` manages shared state.
- `src/styles.css` contains the responsive design system.
- `tests` contains data tests and browser smoke tests.

Deploy `dist` to a static host configured to serve `index.html` for application routes. Serve the app at the domain root unless the Vite base and router configuration are adjusted.
