import { Link } from "react-router";

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <span>Copyright 2027 Anuj Kondawar. All Rights Reserved.</span>
      <nav aria-label="Site information">
        <Link to="/about">About</Link>
        <Link to="/privacy">Privacy</Link>
        <Link to="/terms">Terms</Link>
        <Link to="/licence">Licence</Link>
        <span>Contact: anujkdotexe.in</span>
      </nav>
    </footer>
  );
}
