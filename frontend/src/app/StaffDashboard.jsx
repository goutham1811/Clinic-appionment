import { useCallback } from "react";
import { fill } from "../admin/text.js";
import text from "./app-text.json";
import { AnswerState, DashboardPage, Tiles, day, useAnswer } from "./Dashboard.jsx";
import { ChartPatterns, StatusChart } from "./StatusCharts.jsx";

const t = text.dashboard;

// The figures of the session's own branch. The request names no branch: the server takes it from the session.
export default function StaffDashboard({ call, heading }) {
  const answer = useAnswer(useCallback(() => call("/staff/dashboard"), [call]), heading);
  const branch = answer.data;
  return (
    <DashboardPage heading={heading}>
      <AnswerState answer={answer} failed={t.failed} />
      {branch && (
        <>
          <p>{fill(t.branchToday, { name: branch.name, date: day(branch.date) })}</p>
          <Tiles counts={branch.counts} />
          <ChartPatterns />
          <StatusChart title={t.chart.here} counts={branch.counts} />
        </>
      )}
    </DashboardPage>
  );
}
