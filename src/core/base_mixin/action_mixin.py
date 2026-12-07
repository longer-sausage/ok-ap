"""Action 生命周期：等条件 → 动作 → 验证结果，以及组合等待点击。"""

from __future__ import annotations

import inspect

from ok import WaitFailedException

from src.core.base_mixin._typing import TaskMixinBase
from src.core.detector.hit import Hit


class ActionMixin(TaskMixinBase):
    """判据绑定、结果验证与「等条件 → 动作 → 验证」编排。"""

    def _resolve_detector(self, detector):
        """把判据绑定到宿主任务（识别需要调用任务上的 find_feature / ocr 等方法）。

        适配器在没有宿主时无法工作，因此统一在编排入口处绑定一次：
        这样调用方可以自由构造适配器，不必手动 ``attach``。
        已经是判据（自带 detect）的对象原样返回。

        Args:
            detector: 识别层适配器，或已绑定宿主 / 自带 detect 的判据。

        Returns:
            Detector: 可直接调用 detect(frame) 的判据。
        """
        if detector is None:
            return None

        attach = getattr(detector, "attach", None)
        if callable(attach) and getattr(detector, "_task", None) is None:
            attach(self)

        # 组合器与包装器：递归绑定内部判据
        inner = getattr(detector, "detectors", None)
        if inner:
            for item in inner:
                self._resolve_detector(item)
        elif hasattr(detector, "_detector"):
            self._resolve_detector(detector._detector)

        if not hasattr(detector, "detect"):
            raise TypeError(
                f"判据 {detector!r} 缺少 detect(frame) 方法；"
                "请使用 src.core.detector 下的适配器，或自定义带 detect 的对象"
            )
        return detector

    def wait_expectation(
        self,
        expectation,
        time_out: float = 1.0,
        settle_time: float = 0.0,
        raise_if_not_found: bool = False,
    ):
        """等待一个预期结果成立。

        这是 Action 生命周期的 C（结果验证）收口点：所有「动作之后等某个结果」
        都应走它，以保持 settle 语义一致。

        Args:
            expectation: 判据（``src.core.detector`` 下的适配器）。
            time_out: 最长等待时间。
            settle_time: 预期需「**持续成立**」的秒数；0（默认）= 命中一次即可。
                ⚠️ 非 0 时**每次判定**都要求连续成立够时长（不是总共等这么久），
                会显著增加耗时，只在「等 UI 稳定下来再确认」时开启。
            raise_if_not_found: 超时未命中时是否抛 ``WaitFailedException``。

        Returns:
            Hit | None: 命中返回 Hit；超时返回 None。

        Example:
            >>> self.wait_expectation(
            ...     TemplateDetector(FeatureList.main_ui),
            ...     time_out=2.0,
            ... )
        """
        expectation = self._resolve_detector(expectation)
        result = self.wait_until(
            lambda: expectation.detect(self.next_frame()),
            time_out=time_out,
            settle_time=settle_time,
            raise_if_not_found=raise_if_not_found,
        )
        return result

    @staticmethod
    def _invoke_action(action, target):
        """调用动作回调，兼容 0 参数或 1 参数签名。"""
        if action is None:
            return None
        has_sig = False
        takes_zero = False
        try:
            sig = inspect.signature(action)
            pos_params = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
            has_sig = True
            takes_zero = not pos_params and not has_varargs
        except (ValueError, TypeError):
            pass

        if has_sig:
            return action() if takes_zero else action(target)

        try:
            return action(target)
        except TypeError:
            return action()

    def wait_action_result(
        self,
        action,
        condition=None,
        expect=None,
        time_out: float = 5.0,
        settle_time: float = 0.0,
        max_attempts: int = 1,
        action_delay: float = 0.0,
        after_sleep: float = 0.0,
        expect_time_out: float = 1.0,
        expect_settle_time: float = 0.0,
        while_condition=None,
        repeat_action=None,
        repeat_interval: float = 0.0,
        max_repeat: int = 0,
        draw: bool = False,
        raise_if_not_found: bool = False,
    ) -> Hit | bool | None:
        """执行一次完整 Action 生命周期：等条件 → 动作 → 验证结果。

        三阶段流程：

        1. **等条件**：``condition`` 在 ``time_out`` 内命中才继续；未命中则返回 False。
           若 ``condition`` 为 ``None``，则跳过等待直接执行动作。
        2. **动作 + 验证**：执行 ``action``，再用 ``expect`` 验证；
           未通过则重试，最多 ``max_attempts`` 次。
        3. **持续阶段**（仅当给出 ``while_condition``）：只要 ``while_condition``
           持续命中就重复执行 ``repeat_action``；一旦未命中立即停止；
           每轮之后继续检查 ``expect``，命中即结束并判定成功。

        Args:
            action: 主动作，签名 ``action(hit: Hit) -> bool | None`` 或 ``action() -> bool | None``。
            condition: 前置条件判据（A），默认 ``None``（不等条件直接执行动作）。
            expect: 预期结果判据（C）。``None`` 表示「动作成功即返回」
                （调用方声明该动作没有可验证的结果）。
            time_out: 等待 ``condition`` 命中的总超时；持续阶段也受此总时限约束。
            settle_time: ``condition`` 需持续成立的秒数；0（默认）= 命中一次即可。
                ⚠️ 非 0 时每次判定都要求连续成立够时长，会显著增加耗时。
            max_attempts: 动作最多执行的次数（含首次）。``expect`` 未通过时会继续下一轮。
            action_delay: 每次动作前的延时。
            after_sleep: 每次动作后的延时。
            expect_time_out: 每次验证 ``expect`` 的等待时间。
            expect_settle_time: ``expect`` 需持续成立的秒数；含义同 ``settle_time``。
            while_condition: 持续条件判据（B）；``None`` 时跳过持续阶段。
            repeat_action: 持续阶段重复执行的动作，签名 ``repeat_action(hit) -> None`` 或 ``repeat_action() -> None``。
            repeat_interval: 持续阶段每轮动作的前置延时。
            max_repeat: 持续阶段的动作次数上限；0 表示只受 ``time_out`` 约束。
            draw: 是否画调试框。注意框 4 秒过期，长循环会重复绘制。
            raise_if_not_found: 条件未命中时是否抛 ``WaitFailedException``。

        Returns:
            Hit | bool | None: 命中 ``expect`` 时返回其 ``Hit`` 对象；
                ``expect=None`` 且动作执行成功时返回 ``True``；
                失败或超时未命中时返回 ``None``。

        Example:
            >>> # A≠C：看到宝箱图标 → 点击 → 等解锁界面出现
            >>> self.wait_action_result(
            ...     condition=TemplateDetector(FeatureList.treasure_icon),
            ...     action=lambda hit: self.click(hit.box),
            ...     expect=TemplateDetector(FeatureList.unlock_ui),
            ...     time_out=5, expect_time_out=1.5, max_attempts=2,
            ... )
        """
        condition = self._resolve_detector(condition)
        expect = self._resolve_detector(expect)
        while_condition = self._resolve_detector(while_condition)

        # ── 阶段一：等待前置条件成立 ──
        hit = None
        if condition is not None:
            for frame in self.loop(time_out, yield_frame=True, raise_if_time_out=False):
                hit = condition.detect(frame)
                if hit:
                    break
                self.sleep(0.01)

            if not hit:
                if raise_if_not_found:
                    raise WaitFailedException()
                return None

            # settle：要求条件「持续成立」够长时间才认为稳定
            if settle_time > 0:
                def _still_holds():
                    return bool(condition.detect(self.next_frame()))

                stable = self.wait_until(
                    _still_holds,
                    time_out=settle_time,
                    settle_time=settle_time,
                    raise_if_not_found=False,
                )
                if not stable:
                    if raise_if_not_found:
                        raise WaitFailedException()
                    return None

        # ── 阶段二：执行动作并验证结果 ──
        if max_attempts < 1:
            max_attempts = 1

        for _attempt in range(max_attempts):
            # 条件在 t0 命中，但若 settle_time > 0，动作发生在 t0 + settle_time，
            # 此时目标可能已位移（会动的图标）。重取一帧；取不到则沿用旧值，
            # 不因单帧抖动放弃。
            fresh = condition.detect(self.next_frame()) if condition else None
            target = fresh if fresh is not None else hit

            if draw and condition and target and getattr(target, "box", None) is not None:
                self.draw_boxes(f"action_{condition.name}", [target.box], color="green")

            if action_delay > 0:
                self.sleep(action_delay)
            self._invoke_action(action, target)
            if after_sleep > 0:
                self.sleep(after_sleep)

            if expect is None:
                return True

            result = self.wait_expectation(
                expect,
                time_out=expect_time_out,
                settle_time=expect_settle_time,
            )
            if result:
                return result
            # expect 未通过 → 继续下一轮 attempt

        # ── 阶段三：持续阶段（B 成立期间重复执行附加动作）──
        if while_condition is None or repeat_action is None:
            return None

        for repeat_count, frame in enumerate(self.loop(time_out, yield_frame=True, raise_if_time_out=False)):
            if max_repeat and repeat_count >= max_repeat:
                break

            hit_b = while_condition.detect(frame)
            if not hit_b:
                # B 未命中 → 立即停止附加动作
                break

            if draw and getattr(hit_b, "box", None) is not None:
                self.draw_boxes(f"while_{while_condition.name}", [hit_b.box], color="blue")

            if repeat_interval > 0:
                self.sleep(repeat_interval)
            self._invoke_action(repeat_action, hit_b)

            if expect is not None:
                result = self.wait_expectation(
                    expect,
                    time_out=expect_time_out,
                    settle_time=expect_settle_time,
                )
                if result:
                    return result

        return None

    # ── 组合等待点击 ───────────────────────────────────

    def wait_click_feature(
        self,
        feature,
        horizontal_variance=0,
        vertical_variance=0,
        threshold=0,
        relative_x=0.5,
        relative_y=0.5,
        time_out=0,
        pre_action=None,
        post_action=None,
        box=None,
        raise_if_not_found=True,
        use_gray_scale=False,
        canny_lower=0,
        canny_higher=0,
        click_after_delay=0,
        settle_time=-1,
        after_sleep=0,
        target_height=0,
        alt: bool = False,
    ):
        result = self.wait_until(
            lambda: self.find_one(
                feature,
                horizontal_variance,
                vertical_variance,
                threshold,
                box=box,
                use_gray_scale=use_gray_scale,
                canny_lower=canny_lower,
                canny_higher=canny_higher,
                target_height=target_height,
            ),
            time_out=time_out,
            pre_action=pre_action,
            post_action=post_action,
            raise_if_not_found=raise_if_not_found,
            settle_time=settle_time,
        )
        if result is not None:
            if click_after_delay > 0:
                self.sleep(click_after_delay)
            if alt:
                x, y = result.relative_with_variance(relative_x, relative_y)
                self.click_with_alt(x, y, name=result.name, after_sleep=after_sleep)
            else:
                self.click_box(result, relative_x, relative_y, after_sleep=after_sleep)
            return True
        return False

    def wait_click_ocr(
        self,
        x=0,
        y=0,
        to_x=1,
        to_y=1,
        width=0,
        height=0,
        box=None,
        name=None,
        match=None,
        threshold=0,
        frame=None,
        target_height=0,
        time_out=0,
        raise_if_not_found=False,
        recheck_time=0,
        after_sleep=0,
        post_action=None,
        log=False,
        screenshot=False,
        settle_time=-1,
        lib="default",
        alt: bool = False,
    ):
        """
        等待 OCR 命中后立即点击目标。

        Args:
            x: 区域左上角相对 X 坐标。
            y: 区域左上角相对 Y 坐标。
            to_x: 区域右下角相对 X 坐标。
            to_y: 区域右下角相对 Y 坐标。
            width: 识别区域宽度。
            height: 识别区域高度。
            box: 识别框。
            name: 识别区域名称。
            match: 需要匹配的文本或正则。
            threshold: OCR 置信度阈值。
            frame: 输入帧。
            target_height: 目标缩放高度。
            time_out: 等待超时时间。
            raise_if_not_found: 是否在未找到时抛异常。
            recheck_time: 复检等待时间。
            after_sleep: 点击后等待时间。
            post_action: 后置动作。
            log: 是否记录日志。
            screenshot: 是否截图。
            settle_time: 稳定等待时间。
            lib: OCR 引擎名称。
            alt: 是否使用 alt+click。

        Returns:
            Any: 命中时返回 OCR 结果，否则返回 None。
        """
        result = self.wait_ocr(
            x,
            y,
            width=width,
            height=height,
            to_x=to_x,
            to_y=to_y,
            box=box,
            name=name,
            match=match,
            threshold=threshold,
            frame=frame,
            target_height=target_height,
            time_out=time_out,
            raise_if_not_found=raise_if_not_found,
            post_action=post_action,
            log=log,
            screenshot=screenshot,
            settle_time=settle_time,
            lib=lib,
        )
        if recheck_time > 0:
            self.sleep(recheck_time)
            result = self.ocr(
                x,
                y,
                width=width,
                height=height,
                to_x=to_x,
                to_y=to_y,
                box=box,
                name=name,
                match=match,
                threshold=threshold,
                frame=frame,
                target_height=target_height,
                log=log,
                screenshot=screenshot,
                lib=lib,
            )

        if result is not None:
            if alt:
                self.click_with_alt(result, after_sleep=after_sleep)
            else:
                self.click(result, after_sleep=after_sleep)
            return result

        if isinstance(match, (list, tuple)):
            match_text = [getattr(m, "pattern", m) for m in match]
        else:
            match_text = getattr(match, "pattern", match)
        self.log_info(
            self.tr("wait ocr no box {x} {y} {width} {height} {to_x} {to_y} {match}").format(
                x=x, y=y, width=width, height=height, to_x=to_x, to_y=to_y, match=match_text
            )
        )
