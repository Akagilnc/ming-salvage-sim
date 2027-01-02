import { Children, createElement, type PropsWithChildren } from 'react';
import type { Components, ExtraProps } from 'react-markdown';

export const terms: Record<string, string> = {
  内库: '皇帝私库（内承运库），由皇庄、织造、矿税供入，独立于国库之外。',
  国库: '户部太仓旧饷，收起运与盐商税，支各边年例、京营饷与京官俸。',
  留中: '把奏疏压下不批、不颁也不发回，日后臣工仍可另疏再请。',
  起运: '地方征收后按例应解送太仓（国库）的那部分正赋银。',
  京运补: '太仓按镇拨给九边的年例银，不足额者记欠。',
  官署修缮: '各类官署与建筑的月度修缮养护费（账面科目为建筑维护）。',
  中旨: '不经内阁票拟、由皇帝直接降出的明发圣旨，仍须经外廷议处。',
  封驳: '内阁或科道认为旨意不当，将成命退回请皇帝收回或改办。',
  强颁: '外廷封驳后，皇帝不顾反对以中旨硬行颁出（须付皇威与朝野反噬）。',
  廷推: '九卿重臣会同推举高官空缺人选，呈皇帝圈定。',
  会勘: '由刑部、大理寺、都察院等多衙门联合审理要案。',
  辽饷: '为辽东战事加征的田赋附加，入新饷库，专供关宁等辽事兵马。',
  宗禄: '朝廷按月发放给天下藩王与宗室的禄米银。',
  票拟: '内阁拟定的处理建议，供皇帝朱批采纳或驳回。',
  发回改票: '驳回当前方案，令内阁或原衙门重新拟办。',
  内帑: '皇帝私库（内承运库），独立于户部国库之外。',
  太仓: '户部旧饷库（国库），收起运与盐商税，支各边年例、京营饷与京官俸；辽饷另入新饷库。',
  新饷库: '户部辽饷专账，收辽饷加派与杂项，支关宁、东江等辽事兵马，随收随支，不敷即欠。',
  剿饷库: '户部剿饷专账，本饷未开征时无银。',
  练饷库: '户部练饷专账，本饷未开征时无银。',
  起解: '地方收齐银粮后正式押运上缴朝廷。',
  催科: '官府督催百姓按期缴纳赋税。',
  解银: '地方将征收的税银押运送往京师或边镇。',
  逋赋: '各省州县历年拖欠未缴的赋税。',
  司礼监: '宫中最高太监衙门，掌管代批奏章与印信。',
  东厂: '由太监统领的特务侦缉机构。',
  考成: '朝廷按期考核官员钱粮与政务实绩的制度。',
  署理: '官缺未补时，由他人暂时代理职务。',
};

const pattern = new RegExp(`(${Object.keys(terms).sort((a, b) => b.length - a.length).join('|')})`);

export function glossaryText(text: string) {
  return text.split(pattern).map((part, index) => index % 2
    ? <abbr key={index} className="ming-term" data-tip={terms[part]} aria-label={`${part}：${terms[part]}`}>{part}</abbr>
    : part);
}

// Nested Markdown elements handle their own text, so each term is marked once.
function withGlossary(tag: 'p' | 'li' | 'strong' | 'em') {
  return ({ node, children, ...props }: PropsWithChildren<ExtraProps>) => createElement(tag, props,
    Children.map(children, child => typeof child === 'string' ? glossaryText(child) : child));
}

export const glossaryComponents: Components = {
  p: withGlossary('p'),
  li: withGlossary('li'),
  strong: withGlossary('strong'),
  em: withGlossary('em'),
};
