import { useCallback, useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import LanguageSwitcher from "./LanguageSwitcher";
import { useAuth } from "../contexts/AuthContext";
import { fetchUnreadSummary, logout } from "../api";
import NotificationCenter from "./NotificationCenter";
import CloseIcon from "./CloseIcon";
import useFocusTrap from "../hooks/useFocusTrap";
import useBodyScrollLock from "../hooks/useBodyScrollLock";
import useVisibleInterval from "../hooks/useVisibleInterval";

const assetUrl = (path) => `${import.meta.env.BASE_URL}${path}`;
const EMPTY_SUMMARY = { notifications_unread: 0, messages_unread: 0 };

export default function AppShell({ children, initialUnread = EMPTY_SUMMARY }) {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const [menuOpen, setMenuOpen] = useState(false);
  const [unread, setUnread] = useState(initialUnread);
  const drawerRef = useRef(null);
  const drawerCloseRef = useRef(null);

  const { session, refreshSession } = useAuth();
  const authenticated = Boolean(session?.authenticated);

  const loadUnread = useCallback(async () => {
    try {
      const data = await fetchUnreadSummary();
      setUnread({ ...EMPTY_SUMMARY, ...data });
    } catch {
      // The next poll recovers the counters from the server.
    }
  }, []);

  useEffect(() => {
    if (!authenticated) setUnread(EMPTY_SUMMARY);
  }, [authenticated]);

  useVisibleInterval(loadUnread, 60000, authenticated);

  useEffect(() => {
    if (authenticated) loadUnread();
  }, [authenticated, loadUnread, location.pathname]);

  const handleLogout = async () => {
    try {
      await logout();
    } catch {
      // Cancelled or failed: the session is untouched, so the person stays where they are.
      return;
    }
    await refreshSession();
    navigate("/");
  };

  useEffect(() => {
    setMenuOpen(false);
  }, [location.pathname, location.search]);

  useBodyScrollLock(menuOpen);

  useEffect(() => {
    const drawer = drawerRef.current;
    if (!drawer) return;
    if (menuOpen) drawer.removeAttribute("inert");
    else drawer.setAttribute("inert", "");
  }, [menuOpen]);

  useFocusTrap(menuOpen, drawerRef, { initialFocusRef: drawerCloseRef, onEscape: () => setMenuOpen(false) });

  const messagesUnread = unread.messages_unread || 0;
  const investigationsActive = location.pathname.startsWith("/investigations");
  const isPatient = Boolean(session?.patient?.id);
  const glicoEnabled = Boolean(session?.glicoEnabled);
  const investigationsLabel = t(isPatient ? "cscw.myInvestigations" : "cscw.investigations");

  const renderNavigation = (linkClass) => {
    if (!authenticated) return null;
    return (
      <>
        <NavLink
          to="/dashboard"
          end
          className={({ isActive }) => `${linkClass}${isActive && !location.hash ? " is-active" : ""}`}
        >
          {t(isPatient ? "appShell.nav.patientHome" : "appShell.nav.doctorHome")}
        </NavLink>
        {isPatient ? (
          <NavLink to={`/patients/${session.patient.id}`} className={({ isActive }) => `${linkClass}${isActive ? " is-active" : ""}`}>
            {t("appShell.nav.myPanel")}
          </NavLink>
        ) : null}
        {glicoEnabled ? (
          <NavLink to="/glico" className={({ isActive }) => `${linkClass}${isActive ? " is-active" : ""}`}>
            {t("appShell.nav.assistant")}
          </NavLink>
        ) : null}
        {isPatient ? (
          <NavLink to="/assistant/whatsapp" className={({ isActive }) => `${linkClass}${isActive ? " is-active" : ""}`}>
            {t("appShell.nav.whatsappAssistant")}
          </NavLink>
        ) : null}
        <Link
          to="/dashboard#investigations"
          className={`${linkClass}${investigationsActive || location.hash === "#investigations" ? " is-active" : ""}`}
          aria-label={t("cscw.menuAria", { label: investigationsLabel, count: messagesUnread })}
          aria-current={investigationsActive || location.hash === "#investigations" ? "page" : undefined}
        >
          <span>{investigationsLabel}</span>
          {messagesUnread > 0 ? (
            <span className="react-badge react-badge--count" aria-hidden="true">
              {messagesUnread}
            </span>
          ) : null}
        </Link>
      </>
    );
  };

  return (
    <div className="react-shell">
      <div className="react-shell__backdrop" aria-hidden="true" />
      <button
        type="button"
        className={`react-drawer__overlay${menuOpen ? " is-open" : ""}`}
        aria-label={t("appShell.closeMenu")}
        aria-hidden="true"
        tabIndex={-1}
        onClick={() => setMenuOpen(false)}
      />
      <aside
        ref={drawerRef}
        className={`react-drawer${menuOpen ? " is-open" : ""}`}
        aria-hidden={!menuOpen}
        aria-label={t("appShell.menu")}
      >
        <div className="react-drawer__header">
          <button
            type="button"
            className="react-drawer__close"
            onClick={() => setMenuOpen(false)}
            aria-label={t("appShell.closeMenu")}
            ref={drawerCloseRef}
          >
            <CloseIcon />
          </button>
        </div>
        <nav className="react-drawer__nav" aria-label={t("appShell.mobileNavLabel")}>
          {authenticated ? (
            renderNavigation("react-drawer__link")
          ) : (
            <>
              <NavLink to="/login" className={({ isActive }) => `react-drawer__link${isActive ? " is-active" : ""}`}>
                {t("auth.login")}
              </NavLink>
              <NavLink to="/register" className={({ isActive }) => `react-drawer__link${isActive ? " is-active" : ""}`}>
                {t("auth.register")}
              </NavLink>
            </>
          )}
        </nav>
        <div className="react-drawer__actions">
          <LanguageSwitcher />
          {authenticated ? (
            <button type="button" className="react-button react-button--quiet react-drawer__logout" onClick={handleLogout}>
              {t("auth.logout")}
            </button>
          ) : null}
        </div>
      </aside>
      <div className="react-shell__container">
        <header className="react-topbar">
          <Link className="react-brand" to="/">
            <span className="react-brand__mark">
              <img src={assetUrl("img/mascote-avatar-96.webp")} alt="" width="40" height="40" />
            </span>
            <span>
              <strong>MyGlico</strong>
              <small>{t("appShell.brandTagline")}</small>
            </span>
          </Link>
          <div className="react-topbar__content">
            <nav className="react-nav" aria-label={t("appShell.navLabel")}>
              {renderNavigation("react-nav__link")}
            </nav>
          </div>
          <div className="react-topbar__actions">
            {authenticated ? <NotificationCenter unreadCount={unread.notifications_unread || 0} onChange={loadUnread} /> : null}
            <div className="react-topbar__desktop-actions">
              <LanguageSwitcher />
              {authenticated ? (
                <button type="button" className="react-nav__link react-nav__link--button" onClick={handleLogout}>
                  {t("auth.logout")}
                </button>
              ) : null}
              {!authenticated && location.pathname === "/" ? (
                <Link to="/login" className="react-button react-button--compact">
                  {t("auth.login")}
                </Link>
              ) : null}
            </div>
            <button
              type="button"
              className="react-topbar__menu-button"
              aria-expanded={menuOpen}
              aria-label={t("appShell.openMenu")}
              onClick={() => setMenuOpen(true)}
            >
              <span />
              <span />
              <span />
            </button>
          </div>
        </header>
        <main className="react-main">{children}</main>
        <footer className="react-footer">
          <p>{t("appShell.footerDisclaimer")}</p>
        </footer>
      </div>
    </div>
  );
}
