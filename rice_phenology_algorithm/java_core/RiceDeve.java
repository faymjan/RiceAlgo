/*
 * CropGrop 水稻生育期模型 Java版
 * Code 2020.10.
 * 来源：老师提供原始文件 E:\A-PL\RiceDeve\RiceDeve.java
 * 本文件为原始算法，未修改核心逻辑。
 */
package org.netcia.cropgrow;
import java.util.Calendar;
import java.util.Date;
import java.text.SimpleDateFormat;
import java.text.ParseException;

/**
 * 水稻生育期模型
 * @author NETCIA
 */
public class RiceDeve {
    /**
     *
     * @param WeatherArray,从播种开始的int[0][]-儒历日期,int[1][]-日最高温(乘以10),int[2][]-日最低温(乘以10)
     * @param PlantArray,播种日期，移栽日期
     * @param ParamArray，0-播种深度，1-纬度，2-最适基点温度，3-温度敏感性，4-光周期敏感性，5-基本早熟性，6-基本灌浆期因子，7-伸长节间数,8-花期热胁迫系数
     * @return  //播种，出苗，移栽，分蘖，拔节，孕穗，抽穗，开花，灌浆，成熟
     * @throws Exception
     */
    public int[] GetDeve(int[][] WeatherArray,int[] PlantArray,double[] ParamArray) throws Exception{
        int SowingYearAndDay = PlantArray[0];//水稻播种期
        int TransplantingYearAndDay = PlantArray[1];//水稻移栽期

        Boolean IsTransplanting = true;
        if (TransplantingYearAndDay < 1900000){
            IsTransplanting = false;
        }

        double SDEPTH = ParamArray[0];       //播种深度,出苗计算
        double LAT    = ParamArray[1];       //纬度,日长计算
        double To    =  ParamArray[2];      //基点温度，最适
        double ts     = ParamArray[3];       //品种参数，温度敏感性
        double PS     = ParamArray[4] * 0.01;       //品种参数，光周期敏感性,孟亚利论文28页
        double IE     = ParamArray[5];       //品种参数，基本早熟性
        double FD    = ParamArray[6];       //品种参数，基本灌浆期因子
        double ElongationInternodeNumber = ParamArray[7];  //伸长节间数
        double HeatFactor = ParamArray[8];  //花期热胁迫系数
        double YizaiGDD  = ParamArray[9];  //移栽GDD
        double YizaiPDT  = ParamArray[10];  //移栽PDT

        double Tb = 10; //基点温度，最低
        double Tm = 42;//基点温度，最高
        double Po = 10.5;//最适光周期日长 10.5h

        int rejuvenationYearAndDay = -99;//缓苗结束时间
        Boolean isEmergence = false;//是否出苗
        Boolean isRejuvenationPeriod = false;//是否缓苗期

        double TrplGDD = 0;
        double TrplShockGDD = 0;//缓苗结束时所需达到GDD

        int daysLength = WeatherArray[0].length;
        int emergenceYearAndDay = 1111001;//出苗时间
        int tilleringYearAndDay = 1111001;//分蘖时间
        int jointingYearAndDay = 1111001;//拔节时间
        int bootingYearAndDay = 1111001;//孕穗时间
        int headingYearAndDay = 1111001;//抽穗时间
        int anthesisYearAndDay = 1111001;//开花时间
        int fillingYearAndDay = 1111001;//灌浆时间
        int maturityYearAndDay = 1111001;//成熟时间
        double PDT = 0; //当日PDT
        double GDD = 0; //当日GDD
        double FlowerHDD = 0.0; //抽穗开花后的高温HDD积累
        double Th = 35;         //高温催熟阈值
        int Cool10Days = 0;//小于10度计数
        double EMGDD = 45 + 7 * SDEPTH;//播种到出苗所需热时间
        double TilleringGDD = EMGDD + 450;//分蘖时所需GDD
        double JPDT = 32 - 3.2 * ElongationInternodeNumber;
        int beginDay = -1;
        for (int k = 0; k < daysLength; k++){
            if (WeatherArray[0][k] == SowingYearAndDay){
                beginDay = k;
                break;
            }
        }
        if(beginDay < 0 && TransplantingYearAndDay > 1900001){
            isEmergence = true;
            IsTransplanting = true;
            PDT = YizaiPDT;
            GDD = YizaiGDD;
            for (int k = 0; k < daysLength; k++){
                if (WeatherArray[0][k] == TransplantingYearAndDay){
                    beginDay = k;
                    break;
                }
            }
        }
        for (int k = beginDay; k < daysLength; k++){
              int YearAndDay = WeatherArray[0][k];
              double Tmax = Double.valueOf(WeatherArray[1][k])/10.0;
              double Tmin = Double.valueOf(WeatherArray[2][k])/10.0;
              int DOY = YearAndDay % 1000;
              //判断是否移栽期
              if (IsTransplanting  && YearAndDay == TransplantingYearAndDay ){
                    TrplGDD = GDD;
                    TrplShockGDD = TrplGDD + TrplGDD * 0.15; //缓苗结束时所需达到GDD
                    isRejuvenationPeriod = true;     //移栽后进入缓苗期
              }
              //计算日长
              double RAD = Math.PI / 180;
              double m_DEC = -Math.asin(Math.sin(23.45 * RAD) * Math.cos(2.0 * Math.PI * (DOY + 10.0) / 365.0));
              double m_dSINLD = Math.sin(RAD * LAT) * Math.sin(m_DEC);
              double m_dCOSLD = Math.cos(RAD * LAT) * Math.cos(m_DEC);
              if (m_dCOSLD == 0.0) { m_dCOSLD = 0.001; }
              double SSCC = m_dSINLD / m_dCOSLD;
              double mDAYL = 12.0 * (1.0 + 2.0 * Math.asin(SSCC) / Math.PI) + 40 / 60;
              double hHDD = 0;  // 抽穗开花后每小时高温度日
              double dHDD = 0;  // 抽穗开花后每天高温度日
              double hHDDSum = 0;  //抽穗开花后每小时高温度日积累
              double Temp24Sum = 0.0;
              double[] Temp = new double[24];
              double RTE24Sum = 0.0;
              for (int m = 0; m < 24; m++){
                    Temp[m] = (Tmax + Tmin) / 2 + 0.5 * (Tmax - Tmin) * Math.cos(3.1416 * (m - 14.0) / 12.0);
                    if (PDT >= 32){    //针对籽粒灌浆期的高温催熟现象修改  2010-06 陈
                       if(Temp[m] < Th){
                           hHDD = 0;
                       }
                       else{
                           hHDD = Temp[m] - Th;
                       }
                       if (Temp[m] > To){
                           Temp[m] = To;
                       }

                    }
                    Temp24Sum = Temp24Sum + Temp[m];
                    hHDDSum = hHDDSum + hHDD;
                    //已经出苗，而且不是缓苗期
                    if (!isRejuvenationPeriod)
                    {
                        //出苗前，移栽后缓苗期，不用相关计算
                        double RTEm = 0;
                        if (Temp[m] >= Tb && Tm >= Temp[m])
                        {
                            double tempB = (Tm - To) / (To - Tb);
                            double tempA = ((Temp[m] - Tb) / (To - Tb)) * Math.pow(((Tm - Temp[m]) / (Tm - To)), tempB);
                            RTEm = Math.pow(tempA, ts);
                        }
                        RTE24Sum = RTE24Sum + RTEm;
                    }
                }
                double Tavg = Temp24Sum / 24.0;//平均温度
                dHDD = hHDDSum / 24.0; //平均日HDD
                FlowerHDD = FlowerHDD + dHDD;
                double GDDm = 520;
                if(HeatFactor>0.2){
                    GDDm = 620;
                }
                else if(HeatFactor>0){
                    GDDm = 520;
                }
                else{
                    HeatFactor = 0.15;
                }
                double DTEHS = FlowerHDD / (HeatFactor * GDDm);
                double DTT = Tavg - Tb;
                if (DTT < 0)
                {
                    DTT = 0;
                }
                GDD = GDD + DTT;

                //出苗
                if (!isEmergence && GDD >= EMGDD){
                    isEmergence = true;
                    emergenceYearAndDay = YearAndDay;
                }
                //判断缓苗期结束
                if (isRejuvenationPeriod && GDD >= TrplShockGDD){
                    isRejuvenationPeriod = false;
                    rejuvenationYearAndDay =  YearAndDay;
                }
                //已经出苗，而且不是缓苗期
                double DPE = 0; //每日生理效应
                if (isEmergence && !isRejuvenationPeriod){

                   double DTE = RTE24Sum / 24.0;//每日热效应
                    //每日光周期计算
                    double Pc = Po + Math.pow(1.0 / PS, 0.5);
                    double RPE = 0;
                    if (mDAYL <= Po)
                    {
                        RPE = 1;
                    }
                    else if (mDAYL > Po && mDAYL <= Pc)
                    {
                        RPE = 1 - PS * Math.pow((mDAYL - Po), 2);
                    }
                    //每日生理发育时间计算
                    if (PDT < 8)
                    {
                        DPE = DTE * IE;
                    }
                    else if (PDT < 18)
                    {
                        DPE = DTE * RPE;
                    }
                    else if (PDT < 32)
                    {
                        DPE = DTE;
                    }
                    else if (PDT < 57)
                    {
                        DPE = DTE * FD + DTEHS;
                    }
                    PDT = PDT + DPE;
                }
                if (PDT >= 9 && tilleringYearAndDay <= 1900001)//分蘖时间
                {
                    tilleringYearAndDay =  YearAndDay;
                }

                if(PDT>=JPDT &&jointingYearAndDay <= 1900001)//拔节时间
                {
                    jointingYearAndDay = YearAndDay;
                }
                if (PDT >= 28 && bootingYearAndDay <= 1900001)//孕穗时间
                {
                     bootingYearAndDay = YearAndDay;
                }
                if (PDT >= 32 && headingYearAndDay <= 1900001)//抽穗时间
                {
                    headingYearAndDay =  YearAndDay;
                }
                if (PDT >= 34 && anthesisYearAndDay <= 1900001)//开花时间
                {
                    anthesisYearAndDay = YearAndDay;
                }
                if (PDT >= 40 && fillingYearAndDay <= 1900001)//灌浆时间
                {
                    fillingYearAndDay = YearAndDay;
                }
                if (PDT >= 57 && maturityYearAndDay <= 1900001)//成熟时间
                {
                    maturityYearAndDay = YearAndDay;
                    break;
                }

                if (Tavg < 10){
                    Cool10Days = Cool10Days + 1;
                }
                else{
                    Cool10Days = 0;
                }
                //如果连续平均温低于10度5天，水稻死亡
                if (Cool10Days >= 3){
                    if(fillingYearAndDay <= 0){
                        fillingYearAndDay = YearAndDay;
                    }
                    maturityYearAndDay = YearAndDay;
                    break;
                }
         }
         int[] Deve = new int[10];
        Deve[0] = SowingYearAndDay;     //播种
        Deve[1] = emergenceYearAndDay;  //出苗
        Deve[2] = TransplantingYearAndDay;//移栽
        Deve[3] = tilleringYearAndDay;   //分蘖
        Deve[4] = jointingYearAndDay;    //拔节
        Deve[5] = bootingYearAndDay;     //孕穗
        Deve[6] = headingYearAndDay;     //抽穗
        Deve[7] = anthesisYearAndDay;    //开花
        Deve[8] = fillingYearAndDay;    //灌浆
        Deve[9] = maturityYearAndDay;   //成熟
        return Deve;
    }
    /**
     * 计算儒历日期
     * @param sDate 格式：2020/1/1或者2020-1-1
     * @return 整数，代表当前日期是当年第几天，2020-1-1的返回是2020001
     * @throws ParseException
     */
    private int CalculateRU(String sDate) throws ParseException{
        sDate = sDate.replace("/", "-");
        String theYear = sDate.substring(0, 4);
        String begin = theYear + "-01-01";
        Date endDate = new Date();
        Date beginDate = new Date();
        SimpleDateFormat df = new SimpleDateFormat("yyyy-MM-dd");
        endDate = df.parse(sDate);
        beginDate = df.parse(begin);
        long day= (endDate.getTime()-beginDate.getTime()) / (24*60*60*1000) + 1;
        int YearAndDay = Integer.parseInt(theYear)* 1000 + (int)day;
        return YearAndDay;
    }
    /**
     * 根据年儒历日期返回日期
     * @param YearAndDay，入参2020001
     * @return，返回2020-1-1
     * @throws ParseException
     */
    private String CalculateDate(int YearAndDay) throws ParseException{
        int Year = YearAndDay / 1000;
        int Day = YearAndDay % 1000 - 1;
        String beginYear = Year + "-01-01";
        SimpleDateFormat df = new SimpleDateFormat("yyyy-MM-dd");
        Date beginDate = df.parse(beginYear);
        Calendar c = Calendar.getInstance();
        c.setTime(beginDate);
        c.add(Calendar.DAY_OF_YEAR, Day);
        Date endDate = c.getTime();
        return df.format(endDate);
    }
    private double DayLong(int yearAndday, double latitude){
        int julianday = yearAndday % 1000;
        double RAD = Math.PI / 180;
        double DEC = -Math.asin(Math.sin(23.45 * RAD) * Math.cos(2.0 * Math.PI * (julianday + 10.0) / 365.0));
        double dSINLD = Math.sin(RAD * latitude) * Math.sin(DEC);
        double dCOSLD = Math.cos(RAD * latitude) * Math.cos(DEC);
        if (dCOSLD == 0.0) { dCOSLD = 0.001; }
        double SSCC = dSINLD / dCOSLD;
        double dDAYL = 12.0 * (1.0 + 2.0 * Math.asin(SSCC) / Math.PI) + 40 / 60;
        return dDAYL;
    }
}
