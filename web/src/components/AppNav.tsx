import { NavLink } from "react-router-dom";

import { cx } from "@/utils/cx";

import styles from "./AppNav.module.scss";

const ITEMS = [
  { to: "/chat", label: "问答" },
  { to: "/documents", label: "文档" },
  { to: "/memories", label: "记忆" },
];

export function AppNav() {
  return (
    <nav className={styles.root}>
      <span className={styles.brand}>知识库</span>
      <div className={styles.links}>
        {ITEMS.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            className={({ isActive }) => cx(styles.link, isActive && styles.active)}
          >
            {item.label}
          </NavLink>
        ))}
      </div>
    </nav>
  );
}

