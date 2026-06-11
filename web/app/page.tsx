import ReduxTest from "./component/ReduxTest";

export default function Home() {
  return (
    <div className="welcome">
      <main className="welcome-card">
        <h1 className="welcome-title">
          Welcome to{" "}
          <span className="welcome-brand">InsightX</span>
        </h1>
        <p className="welcome-subtitle">Turning data into insight.</p>
        <div className="welcome-underline" />
        <ReduxTest />
      </main>
    </div>
  );
}
