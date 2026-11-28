import fs from 'node:fs';
import module from 'node:module';
import path from 'node:path';
import url from 'node:url';

// Support extensionless relative .ts imports and JSON imports without import attributes
// used by video/src/types.ts when executed directly with `node --experimental-strip-types`.
module.registerHooks({
  resolve(specifier, context, nextResolve) {
    if (
      (specifier.startsWith('./') || specifier.startsWith('../')) &&
      !path.extname(specifier) &&
      context.parentURL
    ) {
      const basePath = path.resolve(
        path.dirname(url.fileURLToPath(context.parentURL)),
        specifier,
      );
      if (fs.existsSync(`${basePath}.ts`)) {
        return nextResolve(`${specifier}.ts`, context);
      }
      if (fs.existsSync(path.join(basePath, 'index.ts'))) {
        return nextResolve(`${specifier}/index.ts`, context);
      }
    }
    return nextResolve(specifier, context);
  },
  load(fileUrl, context, nextLoad) {
    if (fileUrl.endsWith('.json') && !context.importAttributes?.type) {
      const source = fs.readFileSync(url.fileURLToPath(fileUrl), 'utf8');
      return {format: 'json', source, shortCircuit: true};
    }
    return nextLoad(fileUrl, context);
  },
});

const {validateRenderInput} = await import('../src/validation/validateRenderInput.ts');

type ValidationIssue = {
  file: string;
  path: string;
  scene_id: string | null;
  shot_id: string | null;
  clip_id: string | null;
  code: string;
  message: string;
};

const files = process.argv.slice(2);
if (files.length === 0) {
  process.stdout.write(
    `${JSON.stringify({
      ok: false,
      issues: [
        {
          file: '',
          path: '',
          scene_id: null,
          shot_id: null,
          clip_id: null,
          code: 'io.no_files',
          message: 'Usage: validate-render-input.ts <file.json>...',
        },
      ],
    })}\n`,
  );
  process.exit(2);
}

const allIssues: ValidationIssue[] = [];
let hasReadError = false;

for (const filePath of files) {
  let rawText: string;
  try {
    rawText = fs.readFileSync(filePath, 'utf8');
  } catch (error) {
    hasReadError = true;
    allIssues.push({
      file: filePath,
      path: '',
      scene_id: null,
      shot_id: null,
      clip_id: null,
      code: 'io.read_error',
      message: error instanceof Error ? error.message : String(error),
    });
    continue;
  }

  let parsedJson: unknown;
  try {
    parsedJson = JSON.parse(rawText.replace(/^\uFEFF/, ''));  // PowerShell writes UTF-8 with BOM
  } catch (error) {
    hasReadError = true;
    allIssues.push({
      file: filePath,
      path: '',
      scene_id: null,
      shot_id: null,
      clip_id: null,
      code: 'io.json_parse_error',
      message: error instanceof Error ? error.message : String(error),
    });
    continue;
  }

  const result = validateRenderInput(parsedJson, filePath);
  allIssues.push(...result.issues);
}

const ok = !hasReadError && allIssues.length === 0;
process.stdout.write(`${JSON.stringify({ok, issues: allIssues})}\n`);

if (hasReadError) {
  process.exit(2);
}
process.exit(ok ? 0 : 1);
