import { createRoot } from "react-dom/client";
import "maplibre-gl/dist/maplibre-gl.css";
import "../../static/styles.css";
import { ConsoleApp } from "./ConsoleApp";

const rootElement = document.getElementById("root");

if (!rootElement) {
  throw new Error("Ontology Console root element is missing");
}

createRoot(rootElement).render(<ConsoleApp />);
