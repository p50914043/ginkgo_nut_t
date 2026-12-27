/* 商品监控双轴图：价格线（红/左轴）+ 右轴一条辅助序列（绿/注册仓单，阶梯连线；
   或 紫/安徽电价，月频）
   数据由 /cmdty 页面以 window.CMDTY_CHART 注入：
   {品种码: {dates, price, warrant_dates, warrant, idx2, price2, price2_kind}}。
   仓单公告日与交易日不完全对齐，所以各条线按自己的日期取值，缺日不补 0（阶梯保持前值）。
   电力这类非期货品种没有仓单，右轴让给安徽电价；两者同时存在时只画仓单。 */

function cmdtyAxisDates(s) {
  var seen = {}, out = [];
  var all = (s.dates || []).concat(s.warrant_dates || [], s.idx2 || []);
  for (var i = 0; i < all.length; i++) {
    var d = all[i];
    if (d && !seen[d]) { seen[d] = 1; out.push(d); }
  }
  return out.sort();
}

function cmdtyByDate(dates, vals) {
  var m = {};
  for (var i = 0; i < dates.length; i++) m[dates[i]] = vals[i];
  return m;
}

function cmdtyAlign(dates, m) {
  return dates.map(function (d) {
    return Object.prototype.hasOwnProperty.call(m, d) ? m[d] : null;
  });
}

function renderCmdtyChart(el, s) {
  if (!window.echarts || !el || !s) return;
  var dates = cmdtyAxisDates(s);
  if (!dates.length) {
    el.innerHTML = '<div class="cnone">无价格/仓单序列</div>';
    return;
  }
  var pm = cmdtyByDate(s.dates || [], s.price || []);
  var wm = cmdtyByDate(s.warrant_dates || [], s.warrant || []);
  var hasWarrant = (s.warrant || []).length > 0;    // 非期货品种（电力）只有价格
  var hasPrice2 = (s.price2 || []).length > 0;
  var p2m = cmdtyByDate(s.idx2 || [], s.price2 || []);
  var p2Name = '安徽电价' + (s.price2_kind ? '（' + s.price2_kind + '）' : '');
  var right2 = hasPrice2 && !hasWarrant;            // 右轴只放一条：仓单优先
  var chart = echarts.init(el);
  var series = [
    {name: '价格', type: 'line', yAxisIndex: 0, data: cmdtyAlign(dates, pm),
     showSymbol: false, connectNulls: true,
     lineStyle: {width: 1.6, color: '#d43030'},
     areaStyle: {color: 'rgba(212,48,48,.06)'}}
  ];
  if (hasWarrant) {
    series.push({name: '注册仓单', type: 'line', yAxisIndex: 1,
                 data: cmdtyAlign(dates, wm),
                 step: 'end', showSymbol: false, connectNulls: true,
                 lineStyle: {width: 1.4, color: '#0f9d58'}});
  }
  if (right2) {
    series.push({name: p2Name, type: 'line', yAxisIndex: 1,
                 data: cmdtyAlign(dates, p2m),
                 step: 'end', symbol: 'circle', symbolSize: 7,
                 connectNulls: true, lineStyle: {width: 1.4, color: '#7c3aed'}});
  }
  var yAxes = [
    {type: 'value', name: hasWarrant ? '价格' : '价格（指数/ETF收盘）', scale: true, position: 'left',
     nameTextStyle: {fontSize: 10, color: '#d43030'},
     axisLabel: {fontSize: 10, color: '#d43030'},
     splitLine: {lineStyle: {color: '#eef1f6'}}}
  ];
  if (hasWarrant) {
    yAxes.push({type: 'value', name: '注册仓单', scale: true, position: 'right',
                nameTextStyle: {fontSize: 10, color: '#0f9d58'},
                axisLabel: {fontSize: 10, color: '#0f9d58'},
                splitLine: {show: false}});
  }
  if (right2) {
    yAxes.push({type: 'value', name: '电价(元/千瓦时)', scale: true, position: 'right',
                nameTextStyle: {fontSize: 10, color: '#7c3aed'},
                axisLabel: {fontSize: 10, color: '#7c3aed', formatter: function (v) {
                  return (Math.abs(v) < 10 ? v.toFixed(3) : v);
                }},
                splitLine: {show: false}});
  }
  var legend = ['价格'];
  if (hasWarrant) legend.push('注册仓单');
  if (right2) legend.push(p2Name);
  chart.setOption({
    animation: false,
    grid: {left: 58, right: (hasWarrant || right2) ? 64 : 24, top: 28, bottom: 26},
    tooltip: {trigger: 'axis', axisPointer: {type: 'cross'},
              textStyle: {fontSize: 11}},
    legend: {data: legend, top: 0,
             itemHeight: 8, textStyle: {fontSize: 11}},
    xAxis: {type: 'category', data: dates,
            axisLabel: {fontSize: 10, interval: 'auto'}},
    yAxis: yAxes,
    series: series
  });
  window.addEventListener('resize', function () { chart.resize(); });
}

function renderCmdtyCharts() {
  var data = window.CMDTY_CHART || {};
  var els = document.querySelectorAll('.cchart');
  for (var i = 0; i < els.length; i++) {
    var el = els[i];
    renderCmdtyChart(el, data[el.getAttribute('data-sym')]);
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('DOMContentLoaded', renderCmdtyCharts);
}
