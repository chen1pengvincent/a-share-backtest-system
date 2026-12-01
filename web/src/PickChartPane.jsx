import React, { memo, useLayoutEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, CandlestickChart, LineChart } from "echarts/charts";
import { GridComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([
  BarChart,
  CandlestickChart,
  LineChart,
  GridComponent,
  CanvasRenderer,
]);
export const AXIS_LEFT = 62,
  AXIS_RIGHT = 10;
const UP = "#ad3847",
  DOWN = "#147451",
  FLAT = "#76827c";
export const formatValue = (v, digits = 3) =>
  Number.isFinite(v)
    ? v.toLocaleString("zh-CN", { maximumFractionDigits: digits })
    : "—";
function axisNumber(v) {
  const absolute = Math.abs(v);
  if (absolute >= 1e12) return (v / 1e12).toFixed(1) + "万亿";
  if (absolute >= 1e8) return +(v / 1e8).toFixed(1) + "亿";
  if (absolute >= 1e4) return +(v / 1e4).toFixed(1) + "万";
  return absolute > 0 && absolute < 0.001 ? v.toExponential(1) : formatValue(v);
}

function makeOption(group, rows, start, count) {
  const visible = rows.slice(start, start + count),
    series = [];
  if (group.kind === "price")
    series.push({
      id: "price",
      name: "股票价格",
      type: "candlestick",
      data: visible.map((r) =>
        [r.open, r.close, r.low, r.high].map((v) => v ?? "-"),
      ),
      itemStyle: {
        color: "#fff",
        color0: DOWN,
        borderColor: UP,
        borderColor0: DOWN,
        borderColorDoji: FLAT,
        borderWidth: 1.3,
      },
      barMaxWidth: 36,
    });
  for (const line of group.lines) {
    const values = line.values.slice(start, start + count);
    const common = {
      id: line.key,
      name: line.label,
      type: line.mark,
      data: values.map((v) => v ?? "-"),
      silent: true,
    };
    if (line.mark === "bar") {
      series.push({
        ...common,
        barMaxWidth: 36,
        z: 1,
        data: values.map((v, i) => {
          if (v == null) return "-";
          const sign =
            line.field === "volume"
              ? Math.sign(visible[i].close - visible[i].open)
              : Math.sign(v);
          const color = line.customColor
            ? line.color
            : sign > 0
              ? UP
              : sign < 0
                ? DOWN
                : FLAT;
          return {
            value: v,
            itemStyle: {
              color,
              opacity: 0.75,
              borderColor: color,
              borderType: line.pattern,
              borderWidth: line.width,
            },
          };
        }),
      });
    } else
      series.push({
        ...common,
        showSymbol: count === 1,
        symbolSize: 4,
        connectNulls: false,
        lineStyle: { color: line.color, type: line.pattern, width: line.width },
        itemStyle: { color: line.color },
      });
  }
  return {
    animation: false,
    grid: {
      left: AXIS_LEFT,
      right: AXIS_RIGHT,
      top: 7,
      bottom: 7,
      outerBoundsMode: "none",
    },
    xAxis: {
      type: "category",
      data: visible.map((r) => r.date),
      boundaryGap: true,
      axisLabel: { show: false },
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { show: false },
    },
    yAxis: {
      type: "value",
      scale: !group.lines.some((l) => l.mark === "bar"),
      splitNumber: group.kind === "price" ? 4 : 2,
      axisLabel: {
        color: "#65776d",
        fontSize: 11,
        formatter: axisNumber,
        hideOverlap: true,
        margin: 6,
      },
      splitLine: { lineStyle: { color: "#e1e8e3", width: 1 } },
      axisLine: { show: false },
    },
    series,
  };
}
const Canvas = memo(function Canvas({ group, rows, start, count }) {
  const node = useRef(null),
    chart = useRef(null);
  useLayoutEffect(() => {
    const element = node.current,
      instance = echarts.init(element, null, { renderer: "canvas" });
    chart.current = instance;
    const observer = new ResizeObserver(() => {
      if (element.clientWidth && element.clientHeight) instance.resize();
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      instance.dispose();
      chart.current = null;
    };
  }, []);
  useLayoutEffect(() => {
    chart.current?.setOption(makeOption(group, rows, start, count), {
      notMerge: true,
      silent: true,
    });
  }, [group, rows, start, count]);
  return <div ref={node} className="pc-canvas" />;
});

export default function PickChartPane({
  group,
  rows,
  start,
  count,
  cursor,
  height,
  signalDate,
  dragHandlers,
}) {
  const value = rows[cursor],
    last = rows[start + count - 1];
  const cross = useRef(null);
  const crossValue = useRef(null);
  const latest = last?.date === signalDate;
  const chosen = ((cursor - start + 0.5) * 100) / count;
  const known =
    group.kind === "price"
      ? rows.slice(start, start + count).some((row) => row.close !== null)
      : group.lines.some((line) =>
          line.values.slice(start, start + count).some(Number.isFinite),
        );
  return (
    <section className="pc-pane" aria-label={group.label}>
      <div className="pc-pane-head pc-fixed">
        <strong>
          {group.label}
          {group.kind === "volume" ? "（股）" : ""}
        </strong>
        {group.lines.map((line) => (
          <span key={line.key}>
            <i
              style={{
                borderTop: line.width + "px " + line.pattern + " " + line.color,
              }}
            />
            {line.label}{" "}
            <b>
              {formatValue(
                line.values[cursor],
                line.field === "volume" ? 0 : 4,
              )}
            </b>
          </span>
        ))}
      </div>
      <div
        className="pc-plot"
        style={{ height }}
        data-group={group.id}
        role="img"
        aria-label={
          group.label +
          "，" +
          (value?.date || "") +
          "，" +
          (group.kind === "price"
            ? "收盘 " + formatValue(value?.close)
            : group.lines
                .map((l) => l.label + " " + formatValue(l.values[cursor]))
                .join("，"))
        }
      >
        <Canvas {...{ group, rows, start, count }} />
        {!known && (
          <span className="pc-no-value">
            {group.kind === "price"
              ? "当前窗口缺少有效行情"
              : "当前窗口缺少指标值或预热历史"}
          </span>
        )}
        <div
          className="pc-surface"
          {...dragHandlers}
          onPointerMove={(e) => {
            dragHandlers.onPointerMove(e);
            if (e.pointerType === "touch" || e.buttons) return;
            const box = e.currentTarget.getBoundingClientRect(),
              y = ((e.clientY - box.top) / box.height) * 100;
            const instance = echarts.getInstanceByDom(
              e.currentTarget.parentElement.querySelector(".pc-canvas"),
            );
            const position = instance?.convertFromPixel(
              { yAxisIndex: 0 },
              e.clientY - box.top,
            );
            crossValue.current.textContent =
              known && Number.isFinite(position)
                ? formatValue(position, group.kind === "volume" ? 0 : 4)
                : "";
            cross.current.style.top = y + "%";
            cross.current.hidden = false;
          }}
          onPointerLeave={() => {
            cross.current.hidden = true;
          }}
        >
          {latest && (
            <i
              className="pc-signal"
              style={{ left: ((count - 0.5) * 100) / count + "%" }}
            />
          )}
          <i className="pc-vertical" style={{ left: chosen + "%" }} />
          <i className="pc-horizontal" ref={cross} hidden>
            <span ref={crossValue} />
          </i>
        </div>
      </div>
    </section>
  );
}
