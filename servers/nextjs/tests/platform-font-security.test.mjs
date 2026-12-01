import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { build } from "esbuild";

const projectRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);

async function importForBuild(platformMode, entry = "lib/font-security.ts") {
  const tempDirectory = await mkdtemp(path.join(os.tmpdir(), "font-security-"));
  const outfile = path.join(tempDirectory, "font-security.mjs");
  await build({
    absWorkingDir: projectRoot,
    bundle: true,
    define: {
      "process.env.NEXT_PUBLIC_PLATFORM_MODE": JSON.stringify(platformMode),
    },
    entryPoints: [entry],
    format: "esm",
    outfile,
    platform: "node",
  });
  const module = await import(pathToFileURL(outfile).href);
  await rm(tempDirectory, { recursive: true, force: true });
  return module;
}

test("platform builds allow only same-origin and data font sources", async () => {
  const fontSecurity = await importForBuild("true");
  assert.equal(fontSecurity.REMOTE_FONT_ACCESS_ENABLED, false);
  assert.equal(fontSecurity.isAllowedFontSource("/app_data/fonts/a.ttf"), true);
  assert.equal(fontSecurity.isAllowedFontSource("data:font/woff2;base64,AA"), true);
  assert.equal(fontSecurity.isAllowedFontSource("//cdn.example/a.ttf"), false);
  assert.equal(
    fontSecurity.isAllowedFontSource("https://fonts.googleapis.com/a.css"),
    false,
  );
});

test("standalone upstream builds retain remote font behavior", async () => {
  const fontSecurity = await importForBuild("false");
  assert.equal(fontSecurity.REMOTE_FONT_ACCESS_ENABLED, true);
  assert.equal(fontSecurity.isAllowedFontSource("https://example.test/a.ttf"), true);
});

test("template previews use local fonts and radial cycle images in platform builds", async () => {
  const ui = { elements: [{ type: "text", data: "Preview" }] };
  const fonts = {
    Local: "/app_data/fonts/upload.woff2",
    Google: "https://fonts.googleapis.com/css2?family=Inter",
    External: "https://example.test/remote.woff2",
  };
  const sample = "https://images.unsplash.com/photo-1521737604893-d14cc237f11d?auto=format&fit=crop&w=900&q=80";
  for (const platformMode of ["true", "false"]) {
    const renderer = await importForBuild(platformMode, "lib/template-v2-json-to-html.ts");
    const inserts = await importForBuild(platformMode, "components/slide-editor/insert/insert-elements.ts");
    const [radial] = inserts.createInfographicInsertElements("radial-cycle");
    assert.equal(radial.data.center_image, platformMode === "true" ? null : sample);
    for (const render of [renderer.templateV2UiToHtml, renderer.templateV2UiToHtmlFragment]) {
      const html = render(ui, { fonts });
      assert.match(html, /upload\.woff2/);
      assert.equal(html.includes("fonts.googleapis.com"), platformMode === "false");
      assert.equal(html.includes("remote.woff2"), platformMode === "false");
      radial.data.center_image = sample;
      assert.equal(render({ elements: [radial] }).includes("images.unsplash.com"), platformMode === "false");
      radial.data.center_image = "/app_data/images/user.png";
      assert.match(render({ elements: [radial] }), /user\.png/);
    }
  }
});
