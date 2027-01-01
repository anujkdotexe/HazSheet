import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { Icon } from "./Icon";

export interface NavItem {
  to: string;
  label: string;
  badge?: number;
}

export interface NavigationProps {
  items: ReadonlyArray<NavItem>;
  mainId?: string;
  navLabel?: string;
  skipLabel?: string;
  showSkipLink?: boolean;
}

export function Navigation({
  items,
  mainId = "main-content",
  navLabel = "Main navigation",
  skipLabel = "Skip to main content",
  showSkipLink = true,
}: NavigationProps) {
  const { pathname } = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const navRef = useRef<HTMLElement | null>(null);

  const measureFit = useCallback(() => {
    const wrap = wrapRef.current;
    const nav = navRef.current;
    if (!wrap || !nav) {
      return;
    }
    // A folded menu is hidden and measures as nothing, so measure it open. Nothing is painted in between.
    const folded = wrap.classList.contains("nav-wrap-collapsed");
    wrap.classList.remove("nav-wrap-collapsed");
    const headerInner = wrap.closest(".topbar-inner");
    const wrappedTopbar = headerInner ? headerInner.scrollHeight > 76 : false;
    const overflowing = nav.scrollWidth > nav.clientWidth + 2 || nav.scrollHeight > 48;
    wrap.classList.toggle("nav-wrap-collapsed", folded);
    setCollapsed(wrappedTopbar || overflowing);
  }, []);

  useLayoutEffect(() => {
    measureFit();
  }, [items, measureFit, pathname]);

  useEffect(() => {
    const onResize = () => measureFit();
    window.addEventListener("resize", onResize);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined" && wrapRef.current) {
      ro = new ResizeObserver(() => measureFit());
      ro.observe(wrapRef.current);
      const headerInner = wrapRef.current.closest(".topbar-inner");
      if (headerInner) {
        ro.observe(headerInner);
      }
    }
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
    };
  }, [measureFit]);

  return (
    <>
      {showSkipLink ? (
        <a className="skip-link" href={`#${mainId}`}>
          {skipLabel}
        </a>
      ) : null}
      <div ref={wrapRef} className={collapsed ? "nav-wrap nav-wrap-collapsed" : "nav-wrap"}>
        <button
          type="button"
          className="btn nav-menu-toggle"
          aria-expanded={menuOpen}
          aria-controls="primary-nav-list"
          onClick={() => setMenuOpen((prev) => !prev)}
        >
          <Icon name="menu" size="sm" />
          <span>Menu</span>
        </button>
        <nav
          ref={navRef}
          id="primary-nav-list"
          className={menuOpen ? "nav-bar nav-bar-open" : "nav-bar"}
          aria-label={navLabel}
        >
          {items.map((item) => {
            const isCurrent = pathname === item.to || (item.to === "/admin" && pathname.startsWith("/admin/"));
            return (
              <Link
                key={item.to}
                to={item.to}
                className="nav-link"
                aria-current={isCurrent ? "page" : undefined}
                onClick={() => setMenuOpen(false)}
              >
                <span>{item.label}</span>
                {item.badge !== undefined ? <span className="nav-badge">{item.badge}</span> : null}
              </Link>
            );
          })}
        </nav>
      </div>
    </>
  );
}
