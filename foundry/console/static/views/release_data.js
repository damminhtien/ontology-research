/** Select release entries grouped in the registry API's module map. */
export function getModuleReleases(modules, moduleName) {
  return Object.values(modules ?? {})
    .flat()
    .filter((release) => release.module_iri.endsWith(`/${moduleName}`));
}
